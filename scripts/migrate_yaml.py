#!/usr/bin/env python3
"""Миграция config.yaml со старой singular-формы (xray.inbound/outbound + mode=route)
на новую multi-форму (xray.inbounds/outbounds/rules).

Использование:
    python scripts/migrate_yaml.py <input.yaml> -o <output.yaml>
    python scripts/migrate_yaml.py <input.yaml> --in-place

Соглашение по тегам после миграции:
    inbounds.<protocol>_in       (vless_in / wg_in / socks_in)
    outbounds.direct_out         (для mode='direct')
    outbounds.pool_out           (для mode='pool' без user_routes)
    outbounds.<pool_name>        (для mode='route' — имя пула становится тегом)
"""

from __future__ import annotations

import argparse
import copy
import sys
from pathlib import Path
from typing import Any

import yaml


def _protocol_to_in_tag(protocol: str | None) -> str:
    """Каноническое имя inbound-тега по протоколу."""
    if protocol == "vless":
        return "vless_in"
    if protocol == "wg":
        return "wg_in"
    if protocol == "socks":
        return "socks_in"
    return "main_in"


def _merge_outbound_dicts(default: dict | None, server: dict | None) -> dict | None:
    """Объединяет defaults.xray.outbound и servers.<n>.xray.outbound (server wins пополю)."""
    if default is None and server is None:
        return None
    if default is None:
        return dict(server) if isinstance(server, dict) else None
    if server is None:
        return dict(default)
    merged = dict(default)
    for k, v in server.items():
        merged[k] = v
    return merged


def _strip_nones(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


class _QuotedStr(str):
    """Маркерный подкласс: значения этого типа дампятся с двойными кавычками."""


def _quote_string_values(obj):
    """Рекурсивно оборачивает все строковые ЗНАЧЕНИЯ (но не ключи) в _QuotedStr."""
    if isinstance(obj, dict):
        return {k: _quote_string_values(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_quote_string_values(x) for x in obj]
    if isinstance(obj, str):
        return _QuotedStr(obj)
    return obj


class _QuotedStrDumper(yaml.SafeDumper):
    """SafeDumper, который дампит _QuotedStr с двойными кавычками.

    Мотивация: в YAML 1.1 без кавычек значения вроде '0000000000000000' (short_id)
    или 'yes' могут быть распознаны как число или булево. Конвенция проекта —
    цитировать все строковые ЗНАЧЕНИЯ (ключи остаются без кавычек как идиоматично).
    """


def _quoted_str_representer(dumper: yaml.Dumper, data: _QuotedStr):
    return dumper.represent_scalar("tag:yaml.org,2002:str", str(data), style='"')


_QuotedStrDumper.add_representer(_QuotedStr, _quoted_str_representer)


def migrate(raw: dict[str, Any]) -> dict[str, Any]:
    """Возвращает новую структуру в multi-форме (вход не модифицирует)."""
    raw = copy.deepcopy(raw)

    defaults = raw.get("defaults") or {}
    defaults_xray = defaults.get("xray") or {}
    # Изымаем singular inbound/outbound из defaults — defaults.xray.outbound
    # применяется ниже к каждому серверу индивидуально (modes могут различаться).
    defaults_inbound = defaults_xray.pop("inbound", None) if isinstance(defaults_xray, dict) else None
    defaults_outbound = defaults_xray.pop("outbound", None) if isinstance(defaults_xray, dict) else None

    if defaults_inbound is not None:
        in_tag = _protocol_to_in_tag(defaults_inbound.get("protocol"))
        defaults_xray.setdefault("inbounds", {})[in_tag] = defaults_inbound

    if defaults_xray:
        defaults["xray"] = defaults_xray
    elif "xray" in defaults:
        del defaults["xray"]

    if defaults:
        raw["defaults"] = defaults

    servers = raw.get("servers") or {}
    for server_name, server in list(servers.items()):
        if not isinstance(server, dict):
            continue
        xray = server.get("xray") or {}
        if not isinstance(xray, dict):
            xray = {}

        server_inbound = xray.pop("inbound", None)
        server_outbound = xray.pop("outbound", None)
        merged_outbound = _merge_outbound_dicts(defaults_outbound, server_outbound)

        # Тег для inbound: используем server.protocol, иначе defaults.protocol.
        if server_inbound is not None and server_inbound.get("protocol"):
            chosen_in_tag = _protocol_to_in_tag(server_inbound.get("protocol"))
        elif defaults_inbound is not None:
            chosen_in_tag = _protocol_to_in_tag(defaults_inbound.get("protocol"))
        else:
            chosen_in_tag = "main_in"

        if server_inbound is not None:
            xray.setdefault("inbounds", {})[chosen_in_tag] = server_inbound

        if merged_outbound is not None:
            mode = merged_outbound.get("mode")
            outbounds_map = xray.setdefault("outbounds", {})
            rules = xray.setdefault("rules", [])

            # multi-форма после правки наследования: inbound-теги опт-инятся
            # сервером по присутствию ключа. Если сервер не объявил свой inbound,
            # но мы генерируем правило, ссылающееся на defaults-инбаунд (chosen_in_tag),
            # явно добавляем `inbounds.<chosen_in_tag>: null`, чтобы тег попал
            # в merged-конфиг и пройдя валидацию.
            def _ensure_inbound_optin() -> None:
                if server_inbound is None and defaults_inbound is not None:
                    inbounds_map = xray.setdefault("inbounds", {})
                    inbounds_map.setdefault(chosen_in_tag, None)

            if mode == "direct":
                outbounds_map.setdefault("direct_out", {"mode": "direct"})
                rules.append({"inbound": chosen_in_tag, "outbound": "direct_out"})
                _ensure_inbound_optin()
            elif mode == "pool":
                outbounds_map.setdefault(
                    "pool_out",
                    _strip_nones({
                        "mode": "pool",
                        "user_vnext": merged_outbound.get("user_vnext"),
                        "pool_vnext": merged_outbound.get("pool_vnext"),
                    }),
                )
                rules.append({"inbound": chosen_in_tag, "outbound": "pool_out"})
                _ensure_inbound_optin()
            elif mode == "route":
                user_vnext = merged_outbound.get("user_vnext")
                user_routes = merged_outbound.get("user_routes") or {}
                for user_name, pool_name in user_routes.items():
                    outbounds_map.setdefault(
                        pool_name,
                        _strip_nones({
                            "mode": "pool",
                            "user_vnext": user_vnext,
                            "pool_vnext": pool_name,
                        }),
                    )
                    rules.append(
                        {
                            "inbound": chosen_in_tag,
                            "match": {"users": [user_name]},
                            "outbound": pool_name,
                        }
                    )
                if user_routes:
                    _ensure_inbound_optin()
            elif mode is None:
                # mode не задан и нет defaults — секция outbound фактически пуста, пропускаем.
                pass
            else:
                raise ValueError(f"servers.{server_name}.xray.outbound.mode='{mode}' не поддерживается миграцией")

            # Если ничего не добавилось (например, mode=None), удалим пустые секции.
            if not outbounds_map:
                xray.pop("outbounds", None)
            if not rules:
                xray.pop("rules", None)

        if xray:
            server["xray"] = xray
        elif "xray" in server:
            del server["xray"]

    return raw


# --- CLI ------------------------------------------------------------------


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Миграция singular-формы xray в multi-форму (inbounds/outbounds/rules)"
    )
    parser.add_argument("input", help="Путь к входному config.yaml")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("-o", "--output", help="Путь к выходному файлу")
    group.add_argument("--in-place", action="store_true", help="Перезаписать входной файл результатом миграции")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])
    in_path = Path(args.input)
    raw = yaml.safe_load(in_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise SystemExit(f"{in_path}: корень должен быть словарём")

    migrated = migrate(raw)
    out_text = yaml.dump(
        _quote_string_values(migrated),
        Dumper=_QuotedStrDumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )

    out_path = in_path if args.in_place else Path(args.output)
    out_path.write_text(out_text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
