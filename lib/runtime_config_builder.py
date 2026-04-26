#!/usr/bin/env python3
"""Каркас генератора конфигов для команд `xray set` и `xray get`."""

from __future__ import annotations

import argparse
import json
import logging
import pwd
import re
import subprocess
import sys
import urllib.parse
from dataclasses import asdict, dataclass, field, is_dataclass
from functools import partial
from pathlib import Path
from pprint import pformat
from typing import Any

import yaml


# --- Константы путей -------------------------------------------------------

# Конфиг с описанием инфраструктуры.
DEFAULT_CONFIG_PATH = Path("/etc/tunnel-ops/config.yaml")
# Выходной runtime-конфиг Xray.
DEFAULT_XRAY_OUTPUT_PATH = Path("/usr/local/etc/xray/config.json")
# Выходной runtime-конфиг Caddy.
DEFAULT_CADDY_OUTPUT_PATH = Path("/etc/caddy/Caddyfile")
# Выходной env-файл для systemd-сервиса mtproxy.
DEFAULT_MTPROXY_ENV_OUTPUT_PATH = Path("/etc/tunnel-ops/mtproxy.env")
# Выходной runtime-конфиг sing-box для mtproxy chain-режима.
DEFAULT_SING_BOX_OUTPUT_PATH = Path("/etc/sing-box/config.json")
# Уровень логирования. Меняйте вручную, например на logging.DEBUG.
LOG_LEVEL = logging.DEBUG


def setup_logging() -> None:
    """Настраивает логирование в debug.log в корне репозитория."""
    repo_root = Path(__file__).resolve().parent.parent
    log_path = repo_root / "debug.log"
    logging.basicConfig(
        level=LOG_LEVEL,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        filename=str(log_path),
        filemode="a",
    )


logger = logging.getLogger(__name__)


def _field_required(server_name: str, field_path: str, value: Any) -> Any:
    """Raises ValueError if value is None or empty string."""
    if value is None or value == "":
        raise ValueError(f"Сервер '{server_name}': не задано обязательное поле '{field_path}'")
    return value


# Допустимые символы в пользовательских тегах xray.inbounds/outbounds.
_TAG_GRAMMAR_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
# Зарезервированные точные имена тегов и префиксы (генерируются движком).
_RESERVED_EXACT_TAGS = frozenset({"block", "direct"})
_RESERVED_TAG_PREFIXES = ("__upstream__",)


def _validate_tag_grammar(tag: str, path: str) -> None:
    """Проверяет, что тег соответствует грамматике и не зарезервирован."""
    if not isinstance(tag, str) or not _TAG_GRAMMAR_RE.match(tag):
        raise ValueError(
            f"{path}: тег '{tag}' не соответствует грамматике "
            f"^[A-Za-z][A-Za-z0-9_-]{{0,63}}$"
        )
    if tag in _RESERVED_EXACT_TAGS:
        raise ValueError(f"{path}: тег '{tag}' зарезервирован движком (используется автоматически)")
    for prefix in _RESERVED_TAG_PREFIXES:
        if tag.startswith(prefix):
            raise ValueError(
                f"{path}: тег '{tag}' использует зарезервированный префикс '{prefix}' "
                f"(применяется для авто-генерируемых upstream-outbound'ов)"
            )


def _pretty_log(value: Any) -> str:
    """Возвращает человекочитаемое представление для debug-логов."""
    if is_dataclass(value):
        value = asdict(value)
    return pformat(value, sort_dicts=True, width=120)


# --- Dataclass-структуры: нормализованный YAML ----------------------------

@dataclass(slots=True)
class UserEntry:
    """Объект из секции users.<name>."""

    name: str
    vless_email: str | None = None
    vless_uuid: str | None = None
    wg_ip: str | None = None
    wg_private_key: str | None = None
    wg_public_key: str | None = None


@dataclass(slots=True)
class CaddyBlock:
    """Секция caddy."""

    site_root: str | None = None


@dataclass(slots=True)
class RealityBlock:
    """Секция xray.inbound.vless_param.reality."""

    private_key: str | None = None
    public_key: str | None = None
    short_id: str | None = None
    other_dest_name: str | None = None
    other_dest_port: int | None = None
    caddy_dest_addr: str | None = None
    caddy_dest_port: int | None = None
    caddy_dest_name: str | None = None


@dataclass(slots=True)
class XrayVlessBlock:
    """Секция xray.inbound.vless_param."""

    mode: str | None = None
    users: list[str] = field(default_factory=list)
    reality: RealityBlock = field(default_factory=RealityBlock)


@dataclass(slots=True)
class XrayWgBlock:
    """Секция xray.inbound.wg_param."""

    private_key_server: str | None = None
    public_key_server: str | None = None
    mtu: int | None = None
    users: list[str] = field(default_factory=list)


@dataclass(slots=True)
class XrayInboundBlock:
    """Секция xray.inbound."""

    listen_url: str | None = None
    listen_port: int | None = None
    protocol: str | None = None
    vless_param: XrayVlessBlock = field(default_factory=XrayVlessBlock)
    wg_param: XrayWgBlock = field(default_factory=XrayWgBlock)


@dataclass(slots=True)
class XrayOutboundBlock:
    """Один outbound из xray.outbounds.<tag>."""

    # mode ∈ {direct, pool, node}: direct — freedom; pool — балансировщик по пулу
    # серверов; node — прямой vless-outbound на конкретный сервер из servers.
    mode: str | None = None
    user_vnext: str | None = None
    pool_vnext: str | None = None
    node: str | None = None


@dataclass(slots=True)
class XrayMatchBlock:
    """Условие в xray.rules[i].match."""

    users: list[str] = field(default_factory=list)


@dataclass(slots=True)
class XrayRuleBlock:
    """Один элемент xray.rules: inbound/match → outbound."""

    inbound: str | None = None
    match: XrayMatchBlock | None = None
    outbound: str | None = None


@dataclass(slots=True)
class XrayBlock:
    """Секция xray (multi-форма)."""

    inbounds: dict[str, XrayInboundBlock] = field(default_factory=dict)
    outbounds: dict[str, XrayOutboundBlock] = field(default_factory=dict)
    rules: list[XrayRuleBlock] = field(default_factory=list)


@dataclass(slots=True)
class MtproxyInboundBlock:
    """Секция mtproxy.inbound."""

    mode: str | None = None
    secret: str | None = None
    port: int | None = None
    domain: str | None = None


@dataclass(slots=True)
class MtproxyOutboundBlock:
    """Секция mtproxy.outbound."""

    mode: str | None = None
    chain_ip: str | None = None
    chain_port: int | None = None


@dataclass(slots=True)
class MtproxyBlock:
    """Секция mtproxy."""

    inbound: MtproxyInboundBlock = field(default_factory=MtproxyInboundBlock)
    outbound: MtproxyOutboundBlock = field(default_factory=MtproxyOutboundBlock)


@dataclass(slots=True)
class ServerEntry:
    """Нормализованный servers.<name>."""

    ip: str | None = None
    caddy: CaddyBlock = field(default_factory=CaddyBlock)
    xray: XrayBlock = field(default_factory=XrayBlock)
    mtproxy: MtproxyBlock = field(default_factory=MtproxyBlock)


@dataclass(slots=True)
class ConfigTree:
    """Полный нормализованный config.yaml."""

    defaults: ServerEntry = field(default_factory=ServerEntry)
    users: dict[str, UserEntry] = field(default_factory=dict)
    sites: dict[str, str] = field(default_factory=dict)
    pools: dict[str, list[str]] = field(default_factory=dict)
    servers: dict[str, ServerEntry] = field(default_factory=dict)


# --- Dataclass-структуры: merged-модель -----------------------------------

@dataclass(slots=True)
class MergedServerConfig:
    """Результат merge defaults + servers.<name>."""

    name: str
    ip: str | None = None
    caddy: CaddyBlock = field(default_factory=CaddyBlock)
    xray: XrayBlock = field(default_factory=XrayBlock)
    mtproxy: MtproxyBlock = field(default_factory=MtproxyBlock)


# --- Dataclass-структуры: рабочая модель ----------------------------------

@dataclass(slots=True)
class ResolvedXrayVlessMode:
    """Разобранный mode сервера."""

    transport: str | None = None
    has_reality: bool | None = None
    has_caddy: bool | None = None


@dataclass(slots=True)
class ResolvedReality:
    """Параметры reality после merge defaults + overrides."""

    private_key: str | None = None
    public_key: str | None = None
    short_id: str | None = None
    other_dest_host: str | None = None
    other_dest_port: int | None = None
    caddy_dest_addr: str | None = None
    caddy_dest_port: int | None = None
    caddy_dest_host: str | None = None


@dataclass(slots=True)
class ResolvedXrayVless:
    mode: ResolvedXrayVlessMode | None = None
    users: list[UserEntry] = field(default_factory=list)
    reality: ResolvedReality = field(default_factory=ResolvedReality)


@dataclass(slots=True)
class ResolvedXrayWg:
    """Параметры wg_param после merge defaults + overrides."""

    private_key_server: str | None = None
    public_key_server: str | None = None
    mtu: int | None = None
    users: list[UserEntry] = field(default_factory=list)


@dataclass(slots=True)
class ResolvedXrayInbound:
    """Один inbound из xray_inbounds.<tag> в рабочей модели."""

    tag: str = ""
    listen_url: str | None = None
    listen_port: int | None = None
    protocol: str | None = None
    vless_param: ResolvedXrayVless = field(default_factory=ResolvedXrayVless)
    wg_param: ResolvedXrayWg = field(default_factory=ResolvedXrayWg)


@dataclass(slots=True)
class ResolvedXrayOutbound:
    """Один outbound из xray_outbounds.<tag> в рабочей модели."""

    tag: str = ""
    mode: str | None = None
    user_vnext: UserEntry | None = None
    pool_vnext: str | None = None
    pool_vnext_servers: list[str] = field(default_factory=list)
    node: str | None = None


@dataclass(slots=True)
class ResolvedXrayMatch:
    """Резолвнутое условие в xray_rules[i].match."""

    users: list[UserEntry] = field(default_factory=list)


@dataclass(slots=True)
class ResolvedXrayRule:
    """Резолвнутый элемент xray_rules."""

    inbound_tag: str = ""
    match: ResolvedXrayMatch | None = None
    outbound_tag: str = ""


@dataclass(slots=True)
class ResolvedMtproxyInbound:
    """Секция mtproxy_inbound в рабочей модели сервера."""

    mode: str | None = None
    secret: str | None = None
    port: int | None = None
    domain: str | None = None


@dataclass(slots=True)
class ResolvedMtproxyOutbound:
    """Секция mtproxy_outbound в рабочей модели сервера."""

    mode: str | None = None
    chain_ip: str | None = None
    chain_port: int | None = None


@dataclass(slots=True)
class ResolvedServerConfig:
    """Единая модель сервера для генераторов (multi-форма xray)."""

    name: str
    ip: str | None = None
    caddy: CaddyBlock = field(default_factory=CaddyBlock)
    xray_inbounds: dict[str, ResolvedXrayInbound] = field(default_factory=dict)
    xray_outbounds: dict[str, ResolvedXrayOutbound] = field(default_factory=dict)
    xray_rules: list[ResolvedXrayRule] = field(default_factory=list)
    mtproxy_inbound: ResolvedMtproxyInbound = field(default_factory=ResolvedMtproxyInbound)
    mtproxy_outbound: ResolvedMtproxyOutbound = field(default_factory=ResolvedMtproxyOutbound)


# --- Загрузка/валидация ----------------------------------------------------

def load_yaml(path: Path) -> dict[str, Any]:
    """Читает YAML в словарь."""
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError("config.yaml должен быть словарём в корне")
    logger.debug("load_yaml: parsed data=\n%s", _pretty_log(data))
    return data


def _ensure_dict(value: Any, path: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{path} должен быть словарём")
    return value


def _ensure_list(value: Any, path: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{path} должен быть списком")
    return value


def _ensure_str_or_none(value: Any, path: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{path} должен быть строкой или null")
    return value


def _ensure_int_or_none(value: Any, path: str) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{path} должен быть целым числом или null")
    return value


def _ensure_enum_or_none(value: Any, path: str, allowed: set[str]) -> str | None:
    value = _ensure_str_or_none(value, path)
    if value is not None and value not in allowed:
        raise ValueError(f"{path} должен быть одним из: {' | '.join(sorted(allowed))}")
    return value


def _reject_unknown_keys(node: dict[str, Any], allowed: set[str], path: str) -> None:
    unknown = sorted(set(node) - allowed)
    if unknown:
        raise ValueError(f"{path}: неизвестные ключи: {unknown}")


def _parse_xray_inbound_block(raw: dict[str, Any], path: str) -> XrayInboundBlock:
    """Парсит один inbound из xray.inbounds.<tag>."""
    _reject_unknown_keys(raw, {"listen_url", "listen_port", "protocol", "vless_param", "wg_param"}, path)
    vless_raw = _ensure_dict(raw.get("vless_param"), f"{path}.vless_param")
    reality_raw = _ensure_dict(vless_raw.get("reality"), f"{path}.vless_param.reality")
    wg_raw = _ensure_dict(raw.get("wg_param"), f"{path}.wg_param")
    _reject_unknown_keys(vless_raw, {"mode", "users", "reality"}, f"{path}.vless_param")
    _reject_unknown_keys(
        reality_raw,
        {
            "private_key", "public_key", "short_id",
            "other_dest_name", "other_dest_port",
            "caddy_dest_addr", "caddy_dest_port", "caddy_dest_name",
        },
        f"{path}.vless_param.reality",
    )
    _reject_unknown_keys(
        wg_raw,
        {"private_key_server", "public_key_server", "mtu", "users"},
        f"{path}.wg_param",
    )

    vless_users = _ensure_list(vless_raw.get("users"), f"{path}.vless_param.users")
    for i, u in enumerate(vless_users):
        if not isinstance(u, str) or not u:
            raise ValueError(f"{path}.vless_param.users[{i}] должен быть непустой строкой")

    wg_users = _ensure_list(wg_raw.get("users"), f"{path}.wg_param.users")
    for i, u in enumerate(wg_users):
        if not isinstance(u, str) or not u:
            raise ValueError(f"{path}.wg_param.users[{i}] должен быть непустой строкой")

    return XrayInboundBlock(
        listen_url=_ensure_str_or_none(raw.get("listen_url"), f"{path}.listen_url"),
        listen_port=_ensure_int_or_none(raw.get("listen_port"), f"{path}.listen_port"),
        protocol=_ensure_enum_or_none(raw.get("protocol"), f"{path}.protocol", {"vless", "socks", "wg"}),
        vless_param=XrayVlessBlock(
            mode=_ensure_enum_or_none(
                vless_raw.get("mode"),
                f"{path}.vless_param.mode",
                {"raw-reality", "raw-reality-caddy", "xhttp-reality", "xhttp-reality-caddy"},
            ),
            users=list(vless_users),
            reality=RealityBlock(
                private_key=_ensure_str_or_none(reality_raw.get("private_key"), f"{path}.vless_param.reality.private_key"),
                public_key=_ensure_str_or_none(reality_raw.get("public_key"), f"{path}.vless_param.reality.public_key"),
                short_id=_ensure_str_or_none(reality_raw.get("short_id"), f"{path}.vless_param.reality.short_id"),
                other_dest_name=_ensure_str_or_none(reality_raw.get("other_dest_name"), f"{path}.vless_param.reality.other_dest_name"),
                other_dest_port=_ensure_int_or_none(reality_raw.get("other_dest_port"), f"{path}.vless_param.reality.other_dest_port"),
                caddy_dest_addr=_ensure_str_or_none(reality_raw.get("caddy_dest_addr"), f"{path}.vless_param.reality.caddy_dest_addr"),
                caddy_dest_port=_ensure_int_or_none(reality_raw.get("caddy_dest_port"), f"{path}.vless_param.reality.caddy_dest_port"),
                caddy_dest_name=_ensure_str_or_none(reality_raw.get("caddy_dest_name"), f"{path}.vless_param.reality.caddy_dest_name"),
            ),
        ),
        wg_param=XrayWgBlock(
            private_key_server=_ensure_str_or_none(wg_raw.get("private_key_server"), f"{path}.wg_param.private_key_server"),
            public_key_server=_ensure_str_or_none(wg_raw.get("public_key_server"), f"{path}.wg_param.public_key_server"),
            mtu=_ensure_int_or_none(wg_raw.get("mtu"), f"{path}.wg_param.mtu"),
            users=list(wg_users),
        ),
    )


def _parse_xray_outbound_block(raw: dict[str, Any], path: str) -> XrayOutboundBlock:
    """Парсит один outbound из xray.outbounds.<tag> и валидирует совместимость mode/полей."""
    _reject_unknown_keys(raw, {"mode", "user_vnext", "pool_vnext", "node"}, path)
    mode = _ensure_enum_or_none(raw.get("mode"), f"{path}.mode", {"direct", "pool", "node"})
    user_vnext = _ensure_str_or_none(raw.get("user_vnext"), f"{path}.user_vnext")
    pool_vnext = _ensure_str_or_none(raw.get("pool_vnext"), f"{path}.pool_vnext")
    node = _ensure_str_or_none(raw.get("node"), f"{path}.node")

    # Совместимость полей по mode (валидация на этапе нормализации, до резолва ссылок).
    if mode == "direct":
        for field_name, field_value in (("user_vnext", user_vnext), ("pool_vnext", pool_vnext), ("node", node)):
            if field_value is not None:
                raise ValueError(f"{path}: mode='direct' не допускает поле '{field_name}'")
    elif mode == "pool":
        if pool_vnext is None:
            raise ValueError(f"{path}: mode='pool' требует поля 'pool_vnext'")
        if user_vnext is None:
            raise ValueError(f"{path}: mode='pool' требует поля 'user_vnext'")
        if node is not None:
            raise ValueError(f"{path}: mode='pool' не допускает поля 'node'")
    elif mode == "node":
        if node is None:
            raise ValueError(f"{path}: mode='node' требует поля 'node'")
        if user_vnext is None:
            raise ValueError(f"{path}: mode='node' требует поля 'user_vnext'")
        if pool_vnext is not None:
            raise ValueError(f"{path}: mode='node' не допускает поля 'pool_vnext'")

    return XrayOutboundBlock(mode=mode, user_vnext=user_vnext, pool_vnext=pool_vnext, node=node)


def _parse_xray_match_block(raw: dict[str, Any], path: str) -> XrayMatchBlock:
    """Парсит match-условие; пока поддерживается только поле users."""
    _reject_unknown_keys(raw, {"users"}, path)
    users = _ensure_list(raw.get("users"), f"{path}.users")
    if not users:
        raise ValueError(f"{path}.users: список пользователей не может быть пустым")
    for i, u in enumerate(users):
        if not isinstance(u, str) or not u:
            raise ValueError(f"{path}.users[{i}] должен быть непустой строкой")
    return XrayMatchBlock(users=list(users))


def _parse_xray_rule_block(raw: dict[str, Any], path: str) -> XrayRuleBlock:
    """Парсит элемент xray.rules: inbound и outbound обязательны, match опционален."""
    _reject_unknown_keys(raw, {"inbound", "match", "outbound"}, path)
    inbound = _ensure_str_or_none(raw.get("inbound"), f"{path}.inbound")
    outbound = _ensure_str_or_none(raw.get("outbound"), f"{path}.outbound")
    if not inbound:
        raise ValueError(f"{path}: поле 'inbound' обязательно")
    if not outbound:
        raise ValueError(f"{path}: поле 'outbound' обязательно")
    match_raw = raw.get("match")
    match = None
    if match_raw is not None:
        match = _parse_xray_match_block(_ensure_dict(match_raw, f"{path}.match"), f"{path}.match")
    return XrayRuleBlock(inbound=inbound, match=match, outbound=outbound)


def _parse_xray_block(raw: dict[str, Any], path: str, *, allow_rules: bool) -> XrayBlock:
    """Парсит секцию xray (multi-форма) и ловит legacy-singular схему понятной ошибкой."""
    if "inbound" in raw or "outbound" in raw:
        raise ValueError(
            f"{path}: 'inbound'/'outbound' (singular) больше не поддерживается. "
            f"Используйте {path}.inbounds (map), {path}.outbounds (map) и {path}.rules (list). "
            f"Запустите 'python scripts/migrate_yaml.py <file>' для автоматической миграции."
        )

    allowed_keys = {"inbounds", "outbounds"} | ({"rules"} if allow_rules else set())
    _reject_unknown_keys(raw, allowed_keys, path)

    if "rules" in raw and not allow_rules:
        raise ValueError(
            f"{path}: 'rules' не разрешён в этом контексте — правила задаются "
            f"только в servers.<name>.xray.rules"
        )

    inbounds_raw = _ensure_dict(raw.get("inbounds"), f"{path}.inbounds")
    outbounds_raw = _ensure_dict(raw.get("outbounds"), f"{path}.outbounds")

    inbounds: dict[str, XrayInboundBlock] = {}
    for tag, value in inbounds_raw.items():
        _validate_tag_grammar(tag, f"{path}.inbounds")
        inbound_path = f"{path}.inbounds.{tag}"
        inbounds[tag] = _parse_xray_inbound_block(_ensure_dict(value, inbound_path), inbound_path)

    outbounds: dict[str, XrayOutboundBlock] = {}
    for tag, value in outbounds_raw.items():
        _validate_tag_grammar(tag, f"{path}.outbounds")
        outbound_path = f"{path}.outbounds.{tag}"
        outbounds[tag] = _parse_xray_outbound_block(_ensure_dict(value, outbound_path), outbound_path)

    rules: list[XrayRuleBlock] = []
    rules_raw = _ensure_list(raw.get("rules"), f"{path}.rules") if "rules" in raw else []
    for i, rule_value in enumerate(rules_raw):
        rules.append(_parse_xray_rule_block(_ensure_dict(rule_value, f"{path}.rules[{i}]"), f"{path}.rules[{i}]"))

    return XrayBlock(inbounds=inbounds, outbounds=outbounds, rules=rules)


def _parse_mtproxy_block(raw: dict[str, Any], path: str) -> MtproxyBlock:
    """Парсит секцию mtproxy (схема не меняется относительно legacy)."""
    _reject_unknown_keys(raw, {"inbound", "outbound"}, path)
    in_raw = _ensure_dict(raw.get("inbound"), f"{path}.inbound")
    out_raw = _ensure_dict(raw.get("outbound"), f"{path}.outbound")
    _reject_unknown_keys(in_raw, {"mode", "secret", "port", "domain"}, f"{path}.inbound")
    _reject_unknown_keys(out_raw, {"mode", "chain_ip", "chain_port"}, f"{path}.outbound")
    return MtproxyBlock(
        inbound=MtproxyInboundBlock(
            mode=_ensure_enum_or_none(in_raw.get("mode"), f"{path}.inbound.mode", {"classic", "secure", "fake"}),
            secret=_ensure_str_or_none(in_raw.get("secret"), f"{path}.inbound.secret"),
            port=_ensure_int_or_none(in_raw.get("port"), f"{path}.inbound.port"),
            domain=_ensure_str_or_none(in_raw.get("domain"), f"{path}.inbound.domain"),
        ),
        outbound=MtproxyOutboundBlock(
            mode=_ensure_enum_or_none(out_raw.get("mode"), f"{path}.outbound.mode", {"direct", "chain"}),
            chain_ip=_ensure_str_or_none(out_raw.get("chain_ip"), f"{path}.outbound.chain_ip"),
            chain_port=_ensure_int_or_none(out_raw.get("chain_port"), f"{path}.outbound.chain_port"),
        ),
    )


def _normalize_server_entry(path: str, server_value: Any, *, allow_rules: bool) -> ServerEntry:
    """Парсит один servers.<name> или defaults в ServerEntry."""
    server_raw = _ensure_dict(server_value, path)
    _reject_unknown_keys(server_raw, {"ip", "caddy", "xray", "mtproxy"}, path)

    caddy_raw = _ensure_dict(server_raw.get("caddy"), f"{path}.caddy")
    xray_raw = _ensure_dict(server_raw.get("xray"), f"{path}.xray")
    mt_raw = _ensure_dict(server_raw.get("mtproxy"), f"{path}.mtproxy")
    _reject_unknown_keys(caddy_raw, {"site_root"}, f"{path}.caddy")

    return ServerEntry(
        ip=_ensure_str_or_none(server_raw.get("ip"), f"{path}.ip"),
        caddy=CaddyBlock(site_root=_ensure_str_or_none(caddy_raw.get("site_root"), f"{path}.caddy.site_root")),
        xray=_parse_xray_block(xray_raw, f"{path}.xray", allow_rules=allow_rules),
        mtproxy=_parse_mtproxy_block(mt_raw, f"{path}.mtproxy"),
    )


def normalize_config_tree(raw: object) -> ConfigTree:
    """Нормализует результат yaml.safe_load(...) в ConfigTree (multi-форма xray)."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("config.yaml должен быть словарём в корне")

    root = dict(raw)
    _reject_unknown_keys(root, {"defaults", "users", "sites", "pools", "servers"}, "root")

    defaults_raw = _ensure_dict(root.get("defaults"), "defaults")
    users_raw = _ensure_dict(root.get("users"), "users")
    sites_raw = _ensure_dict(root.get("sites"), "sites")
    pools_raw = _ensure_dict(root.get("pools"), "pools")
    servers_raw = _ensure_dict(root.get("servers"), "servers")

    users: dict[str, UserEntry] = {}
    for user_name, user_value in users_raw.items():
        if not isinstance(user_name, str) or not user_name:
            raise ValueError("users: ключи должны быть непустыми строками")
        user_map = _ensure_dict(user_value, f"users.{user_name}")
        _reject_unknown_keys(
            user_map,
            {"vless_email", "vless_uuid", "wg_ip", "wg_private_key", "wg_public_key"},
            f"users.{user_name}",
        )
        users[user_name] = UserEntry(
            name=user_name,
            vless_email=_ensure_str_or_none(user_map.get("vless_email"), f"users.{user_name}.vless_email"),
            vless_uuid=_ensure_str_or_none(user_map.get("vless_uuid"), f"users.{user_name}.vless_uuid"),
            wg_ip=_ensure_str_or_none(user_map.get("wg_ip"), f"users.{user_name}.wg_ip"),
            wg_private_key=_ensure_str_or_none(user_map.get("wg_private_key"), f"users.{user_name}.wg_private_key"),
            wg_public_key=_ensure_str_or_none(user_map.get("wg_public_key"), f"users.{user_name}.wg_public_key"),
        )

    sites: dict[str, str] = {}
    for site_name, site_value in sites_raw.items():
        if not isinstance(site_name, str) or not site_name:
            raise ValueError("sites: ключи должны быть непустыми строками")
        if not isinstance(site_value, str) or not site_value:
            raise ValueError(f"sites.{site_name} должен быть непустой строкой")
        sites[site_name] = site_value

    pools: dict[str, list[str]] = {}
    for pool_name, pool_value in pools_raw.items():
        if not isinstance(pool_name, str) or not pool_name:
            raise ValueError("pools: ключи должны быть непустыми строками")
        pool_list = _ensure_list(pool_value, f"pools.{pool_name}")
        if not pool_list:
            raise ValueError(f"pools.{pool_name} не должен быть пустым списком")
        normalized_pool: list[str] = []
        for i, item in enumerate(pool_list):
            if not isinstance(item, str) or not item:
                raise ValueError(f"pools.{pool_name}[{i}] должен быть непустой строкой")
            normalized_pool.append(item)
        pools[pool_name] = normalized_pool

    defaults = _normalize_server_entry("defaults", defaults_raw, allow_rules=False)
    servers = {
        name: _normalize_server_entry(f"servers.{name}", value, allow_rules=True)
        for name, value in servers_raw.items()
    }

    config = ConfigTree(defaults=defaults, users=users, sites=sites, pools=pools, servers=servers)
    logger.debug("normalize_config_tree: ConfigTree=\n%s", _pretty_log(config))
    return config


def build_merged_server_configs(config: ConfigTree) -> dict[str, MergedServerConfig]:
    """Строит merged-конфиги серверов (defaults + servers.<name>)."""

    def merge_value(default_value: Any, server_value: Any) -> Any:
        if is_dataclass(default_value) and is_dataclass(server_value):
            merged_kwargs = {
                field_name: merge_value(getattr(default_value, field_name), getattr(server_value, field_name))
                for field_name in default_value.__dataclass_fields__
            }
            return type(default_value)(**merged_kwargs)
        if isinstance(default_value, list) and isinstance(server_value, list):
            return list(server_value) if server_value else list(default_value)
        if isinstance(default_value, dict) and isinstance(server_value, dict):
            # Opt-in по присутствию ключа: в итоговый конфиг попадают только те теги,
            # которые явно упомянуты в server-словаре (значение может быть пустым/None,
            # этого достаточно — поля смерджатся с defaults). Теги, объявленные только
            # в defaults, в merged-конфиг сервера НЕ попадают: defaults служит библиотекой
            # общих заготовок, а сервер выбирает, какие из них ему нужны. Применяется
            # к xray.inbounds/outbounds — единственным dict-полям внутри MergedServerConfig.
            merged_dict: dict[str, Any] = {}
            for key, server_block in server_value.items():
                if key in default_value:
                    merged_dict[key] = merge_value(default_value[key], server_block)
                else:
                    merged_dict[key] = server_block
            return merged_dict
        return server_value if server_value is not None else default_value

    merged_configs: dict[str, MergedServerConfig] = {}
    for server_name, server_cfg in config.servers.items():
        merged_configs[server_name] = MergedServerConfig(
            name=server_name,
            ip=merge_value(config.defaults.ip, server_cfg.ip),
            caddy=merge_value(config.defaults.caddy, server_cfg.caddy),
            xray=merge_value(config.defaults.xray, server_cfg.xray),
            mtproxy=merge_value(config.defaults.mtproxy, server_cfg.mtproxy),
        )
    logger.debug("build_merged_server_configs: merged_configs=\n%s", _pretty_log(merged_configs))
    return merged_configs


# Допустимые vless-режимы и их свойства (transport, has_reality, has_caddy).
_ALLOWED_VLESS_MODES: dict[str, tuple[str, bool, bool]] = {
    "raw-reality": ("tcp", True, False),
    "raw-reality-caddy": ("tcp", True, True),
    "xhttp-reality": ("xhttp", True, False),
    "xhttp-reality-caddy": ("xhttp", True, True),
}


def _is_ref(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def validate_resolved_refs(config: ConfigTree, merged: dict[str, MergedServerConfig]) -> None:
    """Проверяет ссылочную целостность multi-формы между всеми серверами."""
    # Pools должны указывать на известные серверы.
    for pool_name, pool_servers in config.pools.items():
        for i, target_server in enumerate(pool_servers):
            if target_server not in merged:
                raise ValueError(f"pools.{pool_name}[{i}]: server '{target_server}' не найден")

    for server_name, merged_cfg in merged.items():
        caddy_inbound_count = 0
        for tag, inbound in merged_cfg.xray.inbounds.items():
            base_path = f"servers.{server_name}.xray.inbounds.{tag}"

            # users-ссылки в обоих блоках (vless_param.users / wg_param.users).
            for i, user_name in enumerate(inbound.vless_param.users):
                if user_name not in config.users:
                    raise ValueError(f"{base_path}.vless_param.users[{i}]: user '{user_name}' не найден")
            for i, user_name in enumerate(inbound.wg_param.users):
                if user_name not in config.users:
                    raise ValueError(f"{base_path}.wg_param.users[{i}]: user '{user_name}' не найден")

            # reality-ссылки на sites.
            reality = inbound.vless_param.reality
            if _is_ref(reality.other_dest_name) and reality.other_dest_name not in config.sites:
                raise ValueError(f"{base_path}.vless_param.reality.other_dest_name: site '{reality.other_dest_name}' не найден")
            if _is_ref(reality.caddy_dest_name) and reality.caddy_dest_name not in config.sites:
                raise ValueError(f"{base_path}.vless_param.reality.caddy_dest_name: site '{reality.caddy_dest_name}' не найден")

            # На сервере допускается ≤1 vless-inbound с has_caddy=True.
            if inbound.protocol == "vless" and inbound.vless_param.mode is not None:
                if inbound.vless_param.mode not in _ALLOWED_VLESS_MODES:
                    raise ValueError(f"{base_path}.vless_param.mode: неподдерживаемый mode '{inbound.vless_param.mode}'")
                _, _, has_caddy = _ALLOWED_VLESS_MODES[inbound.vless_param.mode]
                if has_caddy:
                    caddy_inbound_count += 1

        if caddy_inbound_count > 1:
            raise ValueError(
                f"servers.{server_name}: на сервере допускается не более одного "
                f"vless-inbound с режимом, использующим caddy"
            )

        # outbounds: user_vnext, pool_vnext, node — все ссылки.
        for tag, outbound in merged_cfg.xray.outbounds.items():
            base_path = f"servers.{server_name}.xray.outbounds.{tag}"
            if _is_ref(outbound.user_vnext) and outbound.user_vnext not in config.users:
                raise ValueError(f"{base_path}.user_vnext: user '{outbound.user_vnext}' не найден")
            if _is_ref(outbound.pool_vnext) and outbound.pool_vnext not in config.pools:
                raise ValueError(f"{base_path}.pool_vnext: pool '{outbound.pool_vnext}' не найден")
            if _is_ref(outbound.node) and outbound.node not in merged:
                raise ValueError(f"{base_path}.node: server '{outbound.node}' не найден")

        # rules: inbound/outbound/match-users.
        for i, rule in enumerate(merged_cfg.xray.rules):
            base_path = f"servers.{server_name}.xray.rules[{i}]"
            if rule.inbound not in merged_cfg.xray.inbounds:
                raise ValueError(f"{base_path}.inbound: '{rule.inbound}' не найден среди inbounds сервера")
            if rule.outbound not in merged_cfg.xray.outbounds:
                raise ValueError(f"{base_path}.outbound: '{rule.outbound}' не найден среди outbounds сервера")
            if rule.match is not None:
                inbound = merged_cfg.xray.inbounds[rule.inbound]
                if inbound.protocol == "socks":
                    raise ValueError(
                        f"{base_path}.match: правила с match.users несовместимы с socks-inbound"
                    )
                for j, user_name in enumerate(rule.match.users):
                    if user_name not in config.users:
                        raise ValueError(f"{base_path}.match.users[{j}]: user '{user_name}' не найден")

        # mtproxy.inbound.domain → site.
        if _is_ref(merged_cfg.mtproxy.inbound.domain) and merged_cfg.mtproxy.inbound.domain not in config.sites:
            raise ValueError(
                f"servers.{server_name}.mtproxy.inbound.domain: site '{merged_cfg.mtproxy.inbound.domain}' не найден"
            )


def build_resolved_server_configs(
    config: ConfigTree,
    merged: dict[str, MergedServerConfig],
) -> dict[str, ResolvedServerConfig]:
    """Строит resolved-модели серверов в multi-форме с проверкой ссылок и циклов."""
    validate_resolved_refs(config, merged)

    # Граф зависимостей server -> servers (через pool_vnext-серверы и outbound.node).
    deps: dict[str, set[str]] = {server_name: set() for server_name in merged}
    for server_name, merged_cfg in merged.items():
        for outbound in merged_cfg.xray.outbounds.values():
            if _is_ref(outbound.pool_vnext):
                deps[server_name].update(config.pools[outbound.pool_vnext])
            if _is_ref(outbound.node):
                deps[server_name].add(outbound.node)

    visit_state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    stack: list[str] = []

    def dfs(server_name: str) -> None:
        state = visit_state.get(server_name, 0)
        if state == 1:
            start = stack.index(server_name)
            cycle = " -> ".join(stack[start:] + [server_name])
            raise ValueError(f"Обнаружен цикл в зависимостях серверов (через pool/node): {cycle}")
        if state == 2:
            return
        visit_state[server_name] = 1
        stack.append(server_name)
        for nxt in deps[server_name]:
            dfs(nxt)
        stack.pop()
        visit_state[server_name] = 2

    for server_name in deps:
        dfs(server_name)

    models: dict[str, ResolvedServerConfig] = {}
    for server_name, merged_cfg in merged.items():
        resolved_inbounds: dict[str, ResolvedXrayInbound] = {}
        for tag, inbound in merged_cfg.xray.inbounds.items():
            protocol = inbound.protocol
            wg_users = (
                [config.users[name] for name in inbound.wg_param.users] if protocol == "wg" else []
            )
            vless_users = (
                [] if protocol in {"socks", "wg"}
                else [config.users[name] for name in inbound.vless_param.users]
            )

            vless_mode: ResolvedXrayVlessMode | None = None
            if protocol not in {"socks", "wg"} and inbound.vless_param.mode is not None:
                transport, has_reality, has_caddy = _ALLOWED_VLESS_MODES[inbound.vless_param.mode]
                vless_mode = ResolvedXrayVlessMode(
                    transport=transport, has_reality=has_reality, has_caddy=has_caddy
                )

            reality = inbound.vless_param.reality
            other_dest_host = (
                config.sites.get(reality.other_dest_name) if _is_ref(reality.other_dest_name) else None
            )
            caddy_dest_host = (
                config.sites.get(reality.caddy_dest_name) if _is_ref(reality.caddy_dest_name) else None
            )

            resolved_inbounds[tag] = ResolvedXrayInbound(
                tag=tag,
                listen_url=inbound.listen_url,
                listen_port=inbound.listen_port,
                protocol=protocol,
                vless_param=ResolvedXrayVless(
                    mode=vless_mode,
                    users=vless_users,
                    reality=ResolvedReality(
                        private_key=reality.private_key,
                        public_key=reality.public_key,
                        short_id=reality.short_id,
                        other_dest_host=other_dest_host,
                        other_dest_port=reality.other_dest_port,
                        caddy_dest_addr=reality.caddy_dest_addr,
                        caddy_dest_port=reality.caddy_dest_port,
                        caddy_dest_host=caddy_dest_host,
                    ),
                ),
                wg_param=ResolvedXrayWg(
                    private_key_server=inbound.wg_param.private_key_server,
                    public_key_server=inbound.wg_param.public_key_server,
                    mtu=inbound.wg_param.mtu,
                    users=wg_users,
                ),
            )

        resolved_outbounds: dict[str, ResolvedXrayOutbound] = {}
        for tag, outbound in merged_cfg.xray.outbounds.items():
            user_vnext_model = (
                config.users.get(outbound.user_vnext) if _is_ref(outbound.user_vnext) else None
            )
            pool_servers = (
                list(config.pools.get(outbound.pool_vnext, []))
                if _is_ref(outbound.pool_vnext)
                else []
            )
            resolved_outbounds[tag] = ResolvedXrayOutbound(
                tag=tag,
                mode=outbound.mode,
                user_vnext=user_vnext_model,
                pool_vnext=outbound.pool_vnext,
                pool_vnext_servers=pool_servers,
                node=outbound.node,
            )

        resolved_rules: list[ResolvedXrayRule] = []
        for rule in merged_cfg.xray.rules:
            match: ResolvedXrayMatch | None = None
            if rule.match is not None:
                match = ResolvedXrayMatch(users=[config.users[u] for u in rule.match.users])
            resolved_rules.append(
                ResolvedXrayRule(inbound_tag=rule.inbound, match=match, outbound_tag=rule.outbound)
            )

        domain_alias = merged_cfg.mtproxy.inbound.domain
        mtproxy_domain = config.sites.get(domain_alias) if _is_ref(domain_alias) else None

        models[server_name] = ResolvedServerConfig(
            name=server_name,
            ip=merged_cfg.ip,
            caddy=merged_cfg.caddy,
            xray_inbounds=resolved_inbounds,
            xray_outbounds=resolved_outbounds,
            xray_rules=resolved_rules,
            mtproxy_inbound=ResolvedMtproxyInbound(
                mode=merged_cfg.mtproxy.inbound.mode,
                secret=merged_cfg.mtproxy.inbound.secret,
                port=merged_cfg.mtproxy.inbound.port,
                domain=mtproxy_domain,
            ),
            mtproxy_outbound=ResolvedMtproxyOutbound(
                mode=merged_cfg.mtproxy.outbound.mode,
                chain_ip=merged_cfg.mtproxy.outbound.chain_ip,
                chain_port=merged_cfg.mtproxy.outbound.chain_port,
            ),
        )

    logger.debug("build_resolved_server_configs: models=\n%s", _pretty_log(models))
    return models


# --- Генераторы артефактов (заглушки) -------------------------------------

def _find_target_vless_inbound(
    target: ResolvedServerConfig, user_vnext_name: str, src_path: str, src_server: str
) -> ResolvedXrayInbound:
    """Возвращает единственный vless-inbound на target, в users которого есть user_vnext."""
    candidates = [
        ib for ib in target.xray_inbounds.values()
        if ib.protocol == "vless" and any(u.name == user_vnext_name for u in ib.vless_param.users)
    ]
    if not candidates:
        raise ValueError(
            f"Сервер '{src_server}': '{src_path}' ссылается на сервер '{target.name}', "
            f"но user_vnext='{user_vnext_name}' не найден ни в одном vless-inbound этого сервера"
        )
    if len(candidates) > 1:
        tags = sorted(ib.tag for ib in candidates)
        raise ValueError(
            f"Сервер '{src_server}': '{src_path}' указывает на сервер '{target.name}' с user_vnext='{user_vnext_name}', "
            f"но он подписан на несколько vless-inbound'ов: {tags}. Сейчас разрешён ровно один — "
            f"уберите user_vnext из лишних inbound'ов на target-сервере"
        )
    return candidates[0]


def _build_xray_inbound_json(inbound: ResolvedXrayInbound, server_name: str) -> dict[str, Any]:
    """Формирует JSON-объект inbound для xray по resolved-модели."""
    _require = partial(_field_required, server_name)
    base_path = f"xray_inbounds.{inbound.tag}"
    listen_url = _require(f"{base_path}.listen_url", inbound.listen_url)
    listen_port = _require(f"{base_path}.listen_port", inbound.listen_port)
    protocol = _require(f"{base_path}.protocol", inbound.protocol)

    if protocol == "socks":
        return {
            "tag": inbound.tag,
            "listen": listen_url,
            "port": listen_port,
            "protocol": "socks",
            "settings": {"auth": "noauth", "udp": True},
        }

    if protocol == "wg":
        wg = inbound.wg_param
        secret_key = _require(f"{base_path}.wg_param.private_key_server", wg.private_key_server)
        mtu = _require(f"{base_path}.wg_param.mtu", wg.mtu)
        peers = [
            {
                "publicKey": _require(f"users.{u.name}.wg_public_key", u.wg_public_key),
                "allowedIPs": [f"{_require(f'users.{u.name}.wg_ip', u.wg_ip)}/32"],
            }
            for u in wg.users
        ]
        return {
            "tag": inbound.tag,
            "listen": listen_url,
            "port": listen_port,
            "protocol": "wireguard",
            "settings": {
                "secretKey": secret_key,
                "peers": peers,
                "mtu": mtu,
            },
        }

    # protocol == "vless"
    mode_info = _require(f"{base_path}.vless_param.mode", inbound.vless_param.mode)
    users = inbound.vless_param.users
    if not users:
        raise ValueError(f"Сервер '{server_name}': не задано обязательное поле '{base_path}.vless_param.users'")
    reality = inbound.vless_param.reality
    _require(f"{base_path}.vless_param.reality.private_key", reality.private_key)
    _require(f"{base_path}.vless_param.reality.short_id", reality.short_id)

    clients: list[dict[str, Any]] = []
    for idx, user in enumerate(users):
        user_uuid = _require(f"{base_path}.vless_param.users[{idx}].vless_uuid", user.vless_uuid)
        user_email = _require(f"{base_path}.vless_param.users[{idx}].vless_email", user.vless_email)
        client: dict[str, Any] = {"id": user_uuid, "email": user_email}
        if mode_info.transport == "tcp":
            client["flow"] = "xtls-rprx-vision"
        clients.append(client)

    if mode_info.has_caddy:
        dest_host = _require(f"{base_path}.vless_param.reality.caddy_dest_addr", reality.caddy_dest_addr)
        dest_port = _require(f"{base_path}.vless_param.reality.caddy_dest_port", reality.caddy_dest_port)
        sni = str(_require(f"{base_path}.vless_param.reality.caddy_dest_host", reality.caddy_dest_host))
    else:
        dest_host = _require(f"{base_path}.vless_param.reality.other_dest_host", reality.other_dest_host)
        dest_port = _require(f"{base_path}.vless_param.reality.other_dest_port", reality.other_dest_port)
        sni = str(_require(f"{base_path}.vless_param.reality.other_dest_host", reality.other_dest_host))

    stream_settings: dict[str, Any] = {
        "network": mode_info.transport,
        "security": "reality",
        "realitySettings": {
            "show": False,
            "dest": f"{dest_host}:{dest_port}",
            "xver": 0,
            "serverNames": [sni],
            "privateKey": reality.private_key,
            "shortIds": [reality.short_id],
        },
    }
    if mode_info.transport == "xhttp":
        stream_settings["xhttpSettings"] = {"path": "/xhttp", "mode": "auto"}
    return {
        "tag": inbound.tag,
        "listen": listen_url,
        "port": listen_port,
        "protocol": "vless",
        "settings": {"clients": clients, "decryption": "none"},
        "streamSettings": stream_settings,
        "sniffing": {"enabled": True, "destOverride": ["http", "tls", "quic"], "routeOnly": True},
    }


def _build_vless_outbound_json(
    tag: str,
    target: ResolvedServerConfig,
    target_inbound: ResolvedXrayInbound,
    user_vnext: UserEntry,
    src_server: str,
) -> dict[str, Any]:
    """Формирует vless-outbound, целящийся в target-сервер через указанный target_inbound."""
    target_path = f"xray_inbounds.{target_inbound.tag}"
    target_ip = _field_required(target.name, "ip", target.ip)
    target_port = _field_required(target.name, f"{target_path}.listen_port", target_inbound.listen_port)
    mode_info = _field_required(
        target.name, f"{target_path}.vless_param.mode", target_inbound.vless_param.mode
    )
    reality = target_inbound.vless_param.reality
    _field_required(target.name, f"{target_path}.vless_param.reality.public_key", reality.public_key)
    _field_required(target.name, f"{target_path}.vless_param.reality.short_id", reality.short_id)
    if mode_info.has_caddy:
        sni = str(_field_required(target.name, f"{target_path}.vless_param.reality.caddy_dest_host", reality.caddy_dest_host))
    else:
        sni = str(_field_required(target.name, f"{target_path}.vless_param.reality.other_dest_host", reality.other_dest_host))

    user_uuid = _field_required(src_server, f"user_vnext({user_vnext.name}).vless_uuid", user_vnext.vless_uuid)
    user_email = _field_required(src_server, f"user_vnext({user_vnext.name}).vless_email", user_vnext.vless_email)

    stream_settings: dict[str, Any] = {
        "network": mode_info.transport,
        "security": "reality",
        "realitySettings": {
            "serverName": sni,
            "fingerprint": "chrome",
            "password": reality.public_key,
            "shortId": reality.short_id,
        },
    }
    if mode_info.transport == "xhttp":
        stream_settings["xhttpSettings"] = {"path": "/xhttp", "mode": "auto"}

    return {
        "tag": tag,
        "protocol": "vless",
        "settings": {
            "vnext": [
                {
                    "address": target_ip,
                    "port": target_port,
                    "users": [{"id": user_uuid, "email": user_email, "encryption": "none"}],
                }
            ]
        },
        "streamSettings": stream_settings,
    }


def _upstream_tag(target_server: str, user_vnext_name: str) -> str:
    return f"__upstream__{target_server}__{user_vnext_name}"


def generate_xray_config(
    model: ResolvedServerConfig,
    models: dict[str, ResolvedServerConfig],
    pools: dict[str, list[str]],  # noqa: ARG001 — оставлено для обратной совместимости вызова
) -> dict[str, Any]:
    """Формирует runtime-конфиг xray для multi-формы (inbounds/outbounds/rules)."""
    # 1. Inbounds.
    inbounds_json = [_build_xray_inbound_json(ib, model.name) for ib in model.xray_inbounds.values()]

    # 2. Внутренние upstream-outbounds: дедуп по (target_server_name, user_vnext_name) ИЗ pool-режимов.
    upstream_outbounds: list[dict[str, Any]] = []
    upstream_seen: set[tuple[str, str]] = set()
    for ob in model.xray_outbounds.values():
        if ob.mode != "pool":
            continue
        if ob.user_vnext is None:
            continue  # уже отвергнуто normalize-валидацией; защита
        for target_server_name in ob.pool_vnext_servers:
            key = (target_server_name, ob.user_vnext.name)
            if key in upstream_seen:
                continue
            upstream_seen.add(key)
            target = models[target_server_name]
            target_inbound = _find_target_vless_inbound(
                target, ob.user_vnext.name,
                f"xray_outbounds.{ob.tag}.pool_vnext({ob.pool_vnext})", model.name,
            )
            upstream_outbounds.append(
                _build_vless_outbound_json(
                    _upstream_tag(target_server_name, ob.user_vnext.name),
                    target, target_inbound, ob.user_vnext, model.name,
                )
            )

    # 3. Пользовательские outbounds: direct → freedom; node → vless; pool → balancer (без отдельного outbound).
    user_outbounds: list[dict[str, Any]] = []
    balancers: list[dict[str, Any]] = []
    for ob in model.xray_outbounds.values():
        if ob.mode == "direct":
            user_outbounds.append({"tag": ob.tag, "protocol": "freedom"})
        elif ob.mode == "node":
            target = models[ob.node]
            target_inbound = _find_target_vless_inbound(
                target, ob.user_vnext.name, f"xray_outbounds.{ob.tag}.node", model.name
            )
            user_outbounds.append(
                _build_vless_outbound_json(ob.tag, target, target_inbound, ob.user_vnext, model.name)
            )
        elif ob.mode == "pool":
            selector = [_upstream_tag(s, ob.user_vnext.name) for s in ob.pool_vnext_servers]
            balancers.append(
                {
                    "tag": ob.tag,
                    "selector": selector,
                    "fallbackTag": "block",
                    "strategy": {"type": "leastPing"},
                }
            )

    # 4. Правила.
    routing_rules = _compile_xray_rules(model)
    routing_rules.append({"type": "field", "network": "tcp,udp", "outboundTag": "block"})

    # 5. Финальная сборка outbounds.
    outbounds_json: list[dict[str, Any]] = list(user_outbounds) + list(upstream_outbounds)
    outbounds_json.append({"tag": "block", "protocol": "blackhole"})

    config: dict[str, Any] = {
        "log": {"loglevel": "info"},
        "inbounds": inbounds_json,
        "outbounds": outbounds_json,
        "routing": {"domainStrategy": "AsIs", "rules": routing_rules, "balancers": balancers},
    }

    upstream_tags_sorted = sorted({ob_dict["tag"] for ob_dict in upstream_outbounds})
    if upstream_tags_sorted:
        config["burstObservatory"] = {
            "subjectSelector": upstream_tags_sorted,
            "pingConfig": {
                "destination": "https://connectivitycheck.gstatic.com/generate_204",
                "connectivity": "",
                "interval": "15m",
                "sampling": 4,
                "timeout": "5s",
                "httpMethod": "HEAD",
            },
        }

    logger.debug("generate_xray_config[%s]: config=\n%s", model.name, _pretty_log(config))
    return config


def _compile_xray_rules(model: ResolvedServerConfig) -> list[dict[str, Any]]:
    """Транслирует resolved-rules в xray-routing-rules с учётом протокола inbound и режима outbound."""
    routing_rules: list[dict[str, Any]] = []
    for rule in model.xray_rules:
        inbound = model.xray_inbounds[rule.inbound_tag]
        outbound = model.xray_outbounds[rule.outbound_tag]

        rule_json: dict[str, Any] = {"type": "field", "inboundTag": [rule.inbound_tag]}

        if rule.match is not None:
            if inbound.protocol == "vless":
                rule_json["user"] = [
                    _field_required(model.name, f"rule.match.users.{u.name}.vless_email", u.vless_email)
                    for u in rule.match.users
                ]
            elif inbound.protocol == "wg":
                rule_json["sourceIP"] = [
                    f"{_field_required(model.name, f'rule.match.users.{u.name}.wg_ip', u.wg_ip)}/32"
                    for u in rule.match.users
                ]
            # socks с match.users отсечён в validate_resolved_refs

        if outbound.mode == "pool":
            rule_json["balancerTag"] = rule.outbound_tag
        else:
            rule_json["outboundTag"] = rule.outbound_tag

        routing_rules.append(rule_json)
    return routing_rules


def generate_caddy_config(model: ResolvedServerConfig, inbound: ResolvedXrayInbound) -> str:
    """Формирует Caddyfile для vless-inbound с режимом, использующим caddy."""
    _require = partial(_field_required, model.name)
    base_path = f"xray_inbounds.{inbound.tag}"
    reality = inbound.vless_param.reality
    caddy_dest_name = _require(f"{base_path}.vless_param.reality.caddy_dest_host", reality.caddy_dest_host)
    caddy_dest_port = _require(f"{base_path}.vless_param.reality.caddy_dest_port", reality.caddy_dest_port)
    caddy_dest_addr = _require(f"{base_path}.vless_param.reality.caddy_dest_addr", reality.caddy_dest_addr)
    site_root = _require("caddy.site_root", model.caddy.site_root)

    caddy_config = (
        f"# Caddy template for {caddy_dest_name}.\n"
        "# Redirects HTTP to HTTPS and serves fallback site on localhost.\n"
        "\n"
        "{\n"
        "    http_port 80\n"
        f"    https_port {caddy_dest_port}\n"
        "}\n"
        "\n"
        f"http://{caddy_dest_name} {{\n"
        f"    redir https://{caddy_dest_name}{{uri}} 308\n"
        "}\n"
        "\n"
        f"https://{caddy_dest_name}:{caddy_dest_port} {{\n"
        f"    bind {caddy_dest_addr}\n"
        "\n"
        "    tls {\n"
        "        issuer acme {\n"
        "            disable_tlsalpn_challenge\n"
        "        }\n"
        "    }\n"
        "\n"
        f"    root * {site_root}\n"
        "    file_server\n"
        "}\n"
    )
    logger.debug("generate_caddy_config[%s]: config=\n%s", model.name, caddy_config)
    return caddy_config


def _client_reality_server_name(server_name: str, inbound: ResolvedXrayInbound) -> str:
    """Возвращает server_name для клиентской ссылки (SNI) указанного vless-inbound."""
    base_path = f"xray_inbounds.{inbound.tag}"
    mode_info = _field_required(server_name, f"{base_path}.vless_param.mode", inbound.vless_param.mode)
    reality = inbound.vless_param.reality
    if mode_info.has_caddy:
        return _field_required(server_name, f"{base_path}.vless_param.reality.caddy_dest_host", reality.caddy_dest_host)
    return _field_required(server_name, f"{base_path}.vless_param.reality.other_dest_host", reality.other_dest_host)


def generate_client_link(model: ResolvedServerConfig, inbound: ResolvedXrayInbound, user: UserEntry) -> str:
    """Формирует клиентскую vless-ссылку для конкретного inbound сервера."""
    def _require(field_path: str, value: Any, *, user_ctx: str | None = None) -> Any:
        if value is None or value == "":
            user_suffix = f" (user: {user_ctx})" if user_ctx else ""
            raise ValueError(f"Сервер '{model.name}': не задано обязательное поле '{field_path}'{user_suffix}")
        return value

    base_path = f"xray_inbounds.{inbound.tag}"
    ip = _require("ip", model.ip)
    listen_port = _require(f"{base_path}.listen_port", inbound.listen_port)
    protocol = _require(f"{base_path}.protocol", inbound.protocol)
    if protocol != "vless":
        raise ValueError(
            f"Сервер '{model.name}': inbound '{inbound.tag}' имеет protocol='{protocol}', "
            f"vless-ссылка не поддерживается"
        )

    mode_info = _require(f"{base_path}.vless_param.mode", inbound.vless_param.mode)
    transport = _require(f"{base_path}.vless_param.mode.transport", mode_info.transport)
    if transport not in {"tcp", "xhttp"}:
        raise ValueError(
            f"Сервер '{model.name}': поле '{base_path}.vless_param.mode.transport' "
            f"поддерживает только 'tcp' или 'xhttp', получено '{transport}'"
        )

    reality = inbound.vless_param.reality
    public_key = _require(f"{base_path}.vless_param.reality.public_key", reality.public_key)
    short_id = _require(f"{base_path}.vless_param.reality.short_id", reality.short_id)
    uuid = _require("user.vless_uuid", user.vless_uuid, user_ctx=user.name)
    sni = _client_reality_server_name(model.name, inbound)

    if transport == "tcp":
        return (
            f"vless://{uuid}@{ip}:{listen_port}"
            f"?type=tcp&security=reality&encryption=none&flow=xtls-rprx-vision"
            f"&sni={sni}&fp=chrome&pbk={public_key}&sid={short_id}"
        )
    return (
        f"vless://{uuid}@{ip}:{listen_port}"
        f"?type=xhttp&security=reality&encryption=none&path=%2Fxhttp&mode=auto"
        f"&sni={sni}&fp=chrome&pbk={public_key}&sid={short_id}"
    )


def _wg_v2rayn_url(model: ResolvedServerConfig, inbound: ResolvedXrayInbound, user: UserEntry) -> str:
    """Возвращает wireguard://-ссылку в формате V2RayN."""
    base_path = f"xray_inbounds.{inbound.tag}"
    wg = inbound.wg_param
    ip = _field_required(model.name, "ip", model.ip)
    port = _field_required(model.name, f"{base_path}.listen_port", inbound.listen_port)
    priv = _field_required(model.name, f"users.{user.name}.wg_private_key", user.wg_private_key)
    pub = _field_required(model.name, f"{base_path}.wg_param.public_key_server", wg.public_key_server)
    mtu = _field_required(model.name, f"{base_path}.wg_param.mtu", wg.mtu)
    wg_ip = _field_required(model.name, f"users.{user.name}.wg_ip", user.wg_ip)
    priv_enc = urllib.parse.quote(priv, safe="")
    pub_enc = urllib.parse.quote(pub, safe="")
    return f"wireguard://{priv_enc}@{ip}:{port}?publickey={pub_enc}&address={wg_ip}%2F32&mtu={mtu}"


def _wg_shadowrocket_config(model: ResolvedServerConfig, inbound: ResolvedXrayInbound, user: UserEntry) -> str:
    """Возвращает WireGuard конфиг в INI-формате для Shadowrocket."""
    base_path = f"xray_inbounds.{inbound.tag}"
    wg = inbound.wg_param
    ip = _field_required(model.name, "ip", model.ip)
    port = _field_required(model.name, f"{base_path}.listen_port", inbound.listen_port)
    priv = _field_required(model.name, f"users.{user.name}.wg_private_key", user.wg_private_key)
    pub = _field_required(model.name, f"{base_path}.wg_param.public_key_server", wg.public_key_server)
    mtu = _field_required(model.name, f"{base_path}.wg_param.mtu", wg.mtu)
    wg_ip = _field_required(model.name, f"users.{user.name}.wg_ip", user.wg_ip)
    return (
        f"[Interface]\n"
        f"PrivateKey = {priv}\n"
        f"Address = {wg_ip}/32\n"
        f"MTU = {mtu}\n"
        f"[Peer]\n"
        f"PublicKey = {pub}\n"
        f"Endpoint = {ip}:{port}"
    )


def generate_client_link_wg(
    model: ResolvedServerConfig,
    inbound: ResolvedXrayInbound,
    user: UserEntry,
    v2rayn_url: str | None = None,
) -> str:
    """Формирует клиентские ссылки для WireGuard: V2RayN + ShadowRocket."""
    if v2rayn_url is None:
        v2rayn_url = _wg_v2rayn_url(model, inbound, user)
    shadowrocket = _wg_shadowrocket_config(model, inbound, user)
    return f"V2RayN:\n{v2rayn_url}\n\nShadowRocket:\n{shadowrocket}"


def generate_client_json_wg(
    model: ResolvedServerConfig, inbound: ResolvedXrayInbound, user: UserEntry
) -> dict[str, Any]:
    """Возвращает минимальный клиентский JSON-конфиг для WireGuard по запросу --json."""
    base_path = f"xray_inbounds.{inbound.tag}"
    wg = inbound.wg_param
    ip = _field_required(model.name, "ip", model.ip)
    port = _field_required(model.name, f"{base_path}.listen_port", inbound.listen_port)
    priv = _field_required(model.name, f"users.{user.name}.wg_private_key", user.wg_private_key)
    pub = _field_required(model.name, f"{base_path}.wg_param.public_key_server", wg.public_key_server)
    mtu = _field_required(model.name, f"{base_path}.wg_param.mtu", wg.mtu)
    wg_ip = _field_required(model.name, f"users.{user.name}.wg_ip", user.wg_ip)
    return {
        "log": {"loglevel": "warning"},
        "inbounds": [
            {
                "listen": "127.0.0.1",
                "port": 10808,
                "protocol": "socks",
                "settings": {"auth": "noauth", "udp": True},
            }
        ],
        "outbounds": [
            {
                "protocol": "wireguard",
                "settings": {
                    "secretKey": priv,
                    "address": [f"{wg_ip}/32"],
                    "peers": [{"publicKey": pub, "endpoint": f"{ip}:{port}"}],
                    "mtu": mtu,
                },
            },
            {"tag": "direct", "protocol": "freedom"},
        ],
    }


def generate_client_json(
    model: ResolvedServerConfig, inbound: ResolvedXrayInbound, user: UserEntry
) -> dict[str, Any]:
    """Возвращает минимальный клиентский JSON-конфиг для vless-inbound по запросу --json."""
    _require = partial(_field_required, model.name)
    base_path = f"xray_inbounds.{inbound.tag}"

    protocol = _require(f"{base_path}.protocol", inbound.protocol)
    if protocol != "vless":
        raise ValueError(
            f"Сервер '{model.name}': inbound '{inbound.tag}' имеет protocol='{protocol}', "
            f"vless-JSON не поддерживается"
        )

    server_ip = _require("ip", model.ip)
    listen_port = _require(f"{base_path}.listen_port", inbound.listen_port)
    mode_info = _require(f"{base_path}.vless_param.mode", inbound.vless_param.mode)

    transport = _require(f"{base_path}.vless_param.mode.transport", mode_info.transport)
    if transport not in {"tcp", "xhttp"}:
        raise ValueError(
            f"Сервер '{model.name}': поле '{base_path}.vless_param.mode.transport' должно быть "
            f"'tcp' или 'xhttp', получено: '{transport}'"
        )

    public_key = _require(f"{base_path}.vless_param.reality.public_key", inbound.vless_param.reality.public_key)
    short_id = _require(f"{base_path}.vless_param.reality.short_id", inbound.vless_param.reality.short_id)
    user_uuid = _require(f"user.vless_uuid (user '{user.name}')", user.vless_uuid)

    stream_settings: dict[str, Any] = {
        "network": transport,
        "security": "reality",
        "realitySettings": {
            "serverName": _client_reality_server_name(model.name, inbound),
            "fingerprint": "chrome",
            "publicKey": public_key,
            "shortId": short_id,
        },
    }
    if transport == "xhttp":
        stream_settings["xhttpSettings"] = {"path": "/xhttp", "mode": "auto"}

    client_json = {
        "log": {"loglevel": "warning"},
        "inbounds": [
            {
                "listen": "127.0.0.1",
                "port": 10808,
                "protocol": "socks",
                "settings": {"auth": "noauth", "udp": True},
            }
        ],
        "outbounds": [
            {
                "protocol": "vless",
                "settings": {
                    "vnext": [
                        {
                            "address": server_ip,
                            "port": listen_port,
                            "users": [{"id": user_uuid, "encryption": "none"}],
                        }
                    ]
                },
                "streamSettings": stream_settings,
            },
            {"tag": "direct", "protocol": "freedom"},
        ],
    }
    logger.debug("generate_client_json[%s][%s]: client_json=\n%s", model.name, inbound.tag, _pretty_log(client_json))
    return client_json


def render_qr(client_link: str) -> str:
    """Генерирует ANSI UTF-8 QR через qrencode для готовой ссылки."""
    try:
        result = subprocess.run(
            ["qrencode", "-t", "ANSIUTF8", client_link],
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise ValueError("Для --qr требуется установленный qrencode") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        raise ValueError(f"Не удалось сгенерировать QR через qrencode: {stderr}") from exc
    return result.stdout.rstrip("\n")


# --- Вспомогательные операции ----------------------------------------------

def resolve_server_name(models: dict[str, ResolvedServerConfig], cli_name: str) -> str:
    """Определяет имя сервера из обязательного параметра `-s`."""
    if cli_name not in models:
        raise ValueError(f"Сервер '{cli_name}' не найден в config.yaml")
    return cli_name


def _inbound_user_names(inbound: ResolvedXrayInbound) -> list[str]:
    """Возвращает список user-имён, привязанных к данному inbound (vless или wg)."""
    if inbound.protocol == "wg":
        return [u.name for u in inbound.wg_param.users]
    if inbound.protocol == "vless":
        return [u.name for u in inbound.vless_param.users]
    return []


def select_inbound_user_pair(
    model: ResolvedServerConfig, cli_user: str | None, cli_inbound_tag: str | None
) -> tuple[ResolvedXrayInbound, UserEntry]:
    """Выбирает (inbound, user) для команды xray get с учётом дизамбигуации.

    Критерий: ищем inbound'ы (vless/wg), в users которых есть cli_user.
    - 0 совпадений → ошибка.
    - 1 совпадение → авто-выбор.
    - ≥2 совпадений → требуется -i/--inbound; иначе ошибка с подсказкой.
    Если cli_inbound_tag задан, он валидируется (тег есть на сервере и user в его users).
    """
    if not cli_user:
        raise ValueError("Параметр -u/--user-name обязателен для xray get")

    candidates: list[ResolvedXrayInbound] = [
        ib for ib in model.xray_inbounds.values()
        if ib.protocol in {"vless", "wg"} and cli_user in _inbound_user_names(ib)
    ]

    if cli_inbound_tag is not None:
        if cli_inbound_tag not in model.xray_inbounds:
            raise ValueError(
                f"На сервере '{model.name}' нет inbound с тегом '{cli_inbound_tag}'. "
                f"Доступные теги: {sorted(model.xray_inbounds)}"
            )
        chosen = model.xray_inbounds[cli_inbound_tag]
        if chosen.protocol not in {"vless", "wg"}:
            raise ValueError(
                f"Inbound '{cli_inbound_tag}' имеет protocol='{chosen.protocol}'. "
                f"xray get поддерживает только vless/wg"
            )
        if cli_user not in _inbound_user_names(chosen):
            raise ValueError(
                f"User '{cli_user}' не подписан на inbound '{cli_inbound_tag}' сервера '{model.name}'"
            )
    elif not candidates:
        raise ValueError(
            f"User '{cli_user}' не подписан ни на один inbound сервера '{model.name}'"
        )
    elif len(candidates) > 1:
        tags = sorted(ib.tag for ib in candidates)
        raise ValueError(
            f"User '{cli_user}' подписан на инбаунды {tags} сервера '{model.name}'. "
            f"Укажите -i/--inbound <тег>"
        )
    else:
        chosen = candidates[0]

    if chosen.protocol == "wg":
        user = next(u for u in chosen.wg_param.users if u.name == cli_user)
    else:
        user = next(u for u in chosen.vless_param.users if u.name == cli_user)
    return chosen, user


def write_json(path: Path, payload: dict[str, Any]) -> None:
    """Записывает JSON-файл с правами 0644."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    path.chmod(0o644)


def write_text(path: Path, content: str) -> None:
    """Записывает текстовый файл с правами 0644."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o644)


def write_mtproxy_env(path: Path, model: ResolvedServerConfig) -> None:
    """Генерирует mtproxy.env в формате key=value для systemd EnvironmentFile."""
    inbound_mode = model.mtproxy_inbound.mode
    outbound_mode = model.mtproxy_outbound.mode
    inbound_secret = model.mtproxy_inbound.secret
    inbound_port = model.mtproxy_inbound.port
    inbound_domain = model.mtproxy_inbound.domain

    if inbound_mode is None:
        raise ValueError("mtproxy_inbound.mode обязателен для генерации mtproxy.env")
    if outbound_mode is None:
        raise ValueError("mtproxy_outbound.mode обязателен для генерации mtproxy.env")
    if inbound_secret is None:
        raise ValueError("mtproxy_inbound.secret обязателен для генерации mtproxy.env")
    if inbound_port is None:
        raise ValueError("mtproxy_inbound.port обязателен для генерации mtproxy.env")
    if inbound_mode == "fake" and inbound_domain is None:
        raise ValueError(
            "mtproxy_inbound.domain обязателен для генерации mtproxy.env при mtproxy_inbound.mode=fake"
        )

    env_lines = [
        # Для unit-файла оставляем только актуальные переменные входящего контура.
        f"MTPROXY_INBOUND_MODE={inbound_mode}",
        f"MTPROXY_OUTBOUND_MODE={outbound_mode}",
        f"MTPROXY_INBOUND_SECRET={inbound_secret}",
        f"MTPROXY_INBOUND_PORT={inbound_port}",
        f"MTPROXY_INBOUND_DOMAIN={inbound_domain or ''}",
    ]
    payload = "\n".join(env_lines) + "\n"
    # Права/владельца файла фиксируем один раз на install (см. mtproxy_prepare_env_file).
    # Здесь только перезаписываем содержимое, чтобы режим (0644) не менялся в рантайме.
    path.write_text(payload, encoding="utf-8")
    logger.debug("write_mtproxy_env: path=%s, content=\n%s", path, payload)


def resolve_uid(user_name: str) -> int:
    """Возвращает UID системного пользователя."""
    try:
        return pwd.getpwnam(user_name).pw_uid
    except KeyError as exc:
        raise ValueError(f"Пользователь '{user_name}' не найден в системе") from exc


def write_sing_box_config(path: Path, model: ResolvedServerConfig, include_uid: int) -> None:
    """Генерирует runtime-конфиг sing-box для mtproxy chain-режима."""
    _require = partial(_field_required, model.name)

    mode = _require("model.mtproxy_outbound.mode", model.mtproxy_outbound.mode)
    if mode != "chain":
        raise ValueError(
            f"Сервер '{model.name}': поле 'model.mtproxy_outbound.mode' должно быть 'chain', получено '{mode}'"
        )

    chain_ip = _require("model.mtproxy_outbound.chain_ip", model.mtproxy_outbound.chain_ip)
    chain_port = _require("model.mtproxy_outbound.chain_port", model.mtproxy_outbound.chain_port)

    payload = {
        "dns": {
            "servers": [
                {
                    "type": "tcp",
                    "server": "1.1.1.1",
                    "detour": "xray-socks",
                }
            ]
        },
        "inbounds": [
            {
                "type": "tun",
                "address": ["172.19.0.1/30"],
                "auto_route": True,
                "auto_redirect": True,
                "include_uid": [include_uid],
            }
        ],
        "outbounds": [
            {
                "type": "socks",
                "tag": "xray-socks",
                # Значения берём из mtproxy_outbound (имена полей config.yaml не меняем).
                "server": chain_ip,
                "server_port": chain_port,
            }
        ],
        "route": {
            "auto_detect_interface": True,
            "rules": [
                {
                    "port": 53,
                    "action": "hijack-dns",
                }
            ],
        },
    }
    write_json(path, payload)
    logger.debug("write_sing_box_config: path=%s, content=\n%s", path, _pretty_log(payload))


def generate_mtproxy_link(model: ResolvedServerConfig) -> str:
    """Строит клиентский tg://-линк для MTProxy с учётом режима."""
    _require = partial(_field_required, model.name)

    ip = _require("model.ip", model.ip)
    mode = _require("model.mtproxy_inbound.mode", model.mtproxy_inbound.mode)
    raw_secret = _require("model.mtproxy_inbound.secret", model.mtproxy_inbound.secret)
    inbound_port = _require("model.mtproxy_inbound.port", model.mtproxy_inbound.port)

    if mode == "classic":
        link_secret = raw_secret
    elif mode == "secure":
        link_secret = f"dd{raw_secret}"
    elif mode == "fake":
        inbound_domain = _require("model.mtproxy_inbound.domain", model.mtproxy_inbound.domain)
        domain_hex = inbound_domain.encode("utf-8").hex()
        link_secret = f"ee{raw_secret}{domain_hex}"
    else:
        raise ValueError(
            "Сервер "
            f"'{model.name}': поле 'model.mtproxy_inbound.mode' поддерживает только "
            f"classic|secure|fake, получено '{mode}'"
        )

    return (
        f"tg://proxy?server={ip}"
        f"&port={inbound_port}"
        f"&secret={link_secret}"
    )


# --- CLI команды -----------------------------------------------------------

def _load_server_model(
    args: argparse.Namespace,
) -> tuple[ConfigTree, dict[str, ResolvedServerConfig], ResolvedServerConfig]:
    """Общий пайплайн загрузки конфига и резолва сервера для command-хэндлеров."""
    config_raw = load_yaml(Path(args.config))
    spec = normalize_config_tree(config_raw)
    models = build_resolved_server_configs(spec, build_merged_server_configs(spec))
    server_name = resolve_server_name(models, args.server_name)
    return spec, models, models[server_name]


def _find_caddy_inbound(model: ResolvedServerConfig) -> ResolvedXrayInbound | None:
    """Находит единственный vless-inbound с режимом, использующим caddy (≤1 гарантирует валидатор)."""
    for inbound in model.xray_inbounds.values():
        if (
            inbound.protocol == "vless"
            and inbound.vless_param.mode is not None
            and inbound.vless_param.mode.has_caddy
        ):
            return inbound
    return None


def command_set(args: argparse.Namespace) -> int:
    """Обработчик `xray set` (генерация файлов, без управления сервисами)."""
    spec, models, model = _load_server_model(args)
    write_json(Path(args.xray_out), generate_xray_config(model, models, spec.pools))
    caddy_inbound = _find_caddy_inbound(model)
    if caddy_inbound is not None:
        write_text(Path(args.caddy_out), generate_caddy_config(model, caddy_inbound))
    return 0


def command_get(args: argparse.Namespace) -> int:
    """Обработчик `xray get` (генерация клиентских артефактов)."""
    if not any((args.json, args.link, args.qr)):
        print("ERROR: xray get requires at least one output flag: --link, --json, or --qr", file=sys.stderr)
        return 1

    _, _, model = _load_server_model(args)
    inbound, user = select_inbound_user_pair(model, args.user_name, args.inbound_tag)

    if inbound.protocol == "wg":
        if args.json:
            print(json.dumps(generate_client_json_wg(model, inbound, user), ensure_ascii=False, indent=2))
        wg_url = _wg_v2rayn_url(model, inbound, user) if args.link else None
        if args.link:
            print(generate_client_link_wg(model, inbound, user, wg_url))
        if args.qr:
            print(render_qr(_wg_shadowrocket_config(model, inbound, user)))
    else:
        # client_link нужен и для --link, и для --qr — строим если запрошен любой из двух.
        client_link = generate_client_link(model, inbound, user) if (args.link or args.qr) else None
        if args.json:
            print(json.dumps(generate_client_json(model, inbound, user), ensure_ascii=False, indent=2))
        if args.link:
            print(client_link)
        if args.qr:
            print(render_qr(client_link))

    return 0


def command_has_caddy(args: argparse.Namespace) -> int:
    """Возвращает код 0, если у сервера есть vless-inbound с режимом, использующим caddy."""
    _, _, model = _load_server_model(args)
    return 0 if _find_caddy_inbound(model) is not None else 1


def command_mtproxy_set(args: argparse.Namespace) -> int:
    """Обработчик `mtproxy set` (генерация mtproxy.env и конфига sing-box)."""
    _, _, model = _load_server_model(args)
    # env-файл нужен всегда, так как его читает systemd unit.
    write_mtproxy_env(Path(args.mtproxy_env_out), model)
    if model.mtproxy_outbound.mode == "chain":
        # В chain-режиме sing-box обязателен, include_uid берём у пользователя mtproxy_user.
        write_sing_box_config(Path(args.sing_box_out), model, resolve_uid(args.mtproxy_user))
    return 0


def command_mtproxy_get(args: argparse.Namespace) -> int:
    """Обработчик `mtproxy get` (генерация клиентского tg://-линка)."""
    _, _, model = _load_server_model(args)
    print(generate_mtproxy_link(model))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Создаёт CLI-парсер."""
    parser = argparse.ArgumentParser(description="Config helper for ./tunnel-ops.sh xray set/get")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to config.yaml")

    subparsers = parser.add_subparsers(dest="command", required=True)

    parser_set = subparsers.add_parser("set", help="Build xray/caddy configs for selected server")
    parser_set.add_argument("-s", "--server-name", dest="server_name", required=True, help="Server name")
    parser_set.add_argument("--xray-out", default=str(DEFAULT_XRAY_OUTPUT_PATH), help="Output path for xray config")
    parser_set.add_argument("--caddy-out", default=str(DEFAULT_CADDY_OUTPUT_PATH), help="Output path for caddy config")
    parser_set.set_defaults(handler=command_set)

    parser_get = subparsers.add_parser("get", help="Build client config artifacts")
    parser_get.add_argument("-s", "--server-name", dest="server_name", required=True, help="Server name")
    parser_get.add_argument("-u", "--user-name", dest="user_name", required=True, help="User name")
    parser_get.add_argument(
        "-i", "--inbound", dest="inbound_tag", default=None,
        help="Inbound tag (required when user is in multiple inbounds on this server)",
    )
    parser_get.add_argument("--json", action="store_true", help="Output JSON client config")
    parser_get.add_argument("--link", action="store_true", help="Output share link")
    parser_get.add_argument("--qr", action="store_true", help="Output QR payload")
    parser_get.set_defaults(handler=command_get)

    parser_has_caddy = subparsers.add_parser(
        "has-caddy",
        help="Exit 0 if selected server mode includes caddy, else exit 1",
    )
    # `-n` сохранён для обратной совместимости с lib/xray.sh; `-s` — для единообразия с остальными сабкомандами.
    parser_has_caddy.add_argument("-s", "-n", "--server-name", dest="server_name", required=True, help="Server name")
    parser_has_caddy.set_defaults(handler=command_has_caddy)

    parser_mtproxy_set = subparsers.add_parser(
        "mtproxy-set",
        help="Build mtproxy runtime files (mtproxy.env, sing-box config)",
    )
    parser_mtproxy_set.add_argument("-s", "--server-name", dest="server_name", required=True, help="Server name")
    parser_mtproxy_set.add_argument(
        "--mtproxy-env-out",
        default=str(DEFAULT_MTPROXY_ENV_OUTPUT_PATH),
        help="Output path for mtproxy.env",
    )
    parser_mtproxy_set.add_argument(
        "--sing-box-out",
        default=str(DEFAULT_SING_BOX_OUTPUT_PATH),
        help="Output path for sing-box config",
    )
    parser_mtproxy_set.add_argument(
        "--mtproxy-user",
        default="mtproxy_user",
        help="System user for include_uid in sing-box config",
    )
    parser_mtproxy_set.set_defaults(handler=command_mtproxy_set)

    parser_mtproxy_get = subparsers.add_parser(
        "mtproxy-get",
        help="Build MTProxy client tg:// link",
    )
    parser_mtproxy_get.add_argument("-s", "--server-name", dest="server_name", required=True, help="Server name")
    parser_mtproxy_get.set_defaults(handler=command_mtproxy_get)

    return parser


def main() -> int:
    """Точка входа."""
    setup_logging()
    parser = build_parser()
    args = parser.parse_args()
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
