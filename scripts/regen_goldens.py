#!/usr/bin/env python3
"""Регенерирует/проверяет golden-артефакты в examples/.

Обходит examples/*/config.yaml и для каждой директории генерирует те же
файлы, которые лежат там как ожидаемые: xray.config.json, Caddyfile,
client.json, client.link.txt, mtproxy.env, mtproxy.link.txt,
sing-box.config.json.

Использование:
    python scripts/regen_goldens.py            # перезаписать
    python scripts/regen_goldens.py --check    # exit 1 при дрейфе
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "lib"))

from runtime_config_builder import (  # noqa: E402
    ResolvedServerConfig,
    ResolvedXrayInbound,
    build_merged_server_configs,
    build_resolved_server_configs,
    generate_caddy_config,
    generate_client_json,
    generate_client_json_wg,
    generate_client_link,
    generate_client_link_wg,
    generate_mtproxy_link,
    generate_xray_config,
    normalize_config_tree,
    setup_logging,
    write_mtproxy_env,
    write_sing_box_config,
)


def _build(config_path: Path):
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    spec = normalize_config_tree(raw)
    merged = build_merged_server_configs(spec)
    models = build_resolved_server_configs(spec, merged)
    return spec, models


def _find_caddy_inbound(model: ResolvedServerConfig) -> ResolvedXrayInbound | None:
    for ib in model.xray_inbounds.values():
        if (
            ib.protocol == "vless"
            and ib.vless_param.mode is not None
            and ib.vless_param.mode.has_caddy
        ):
            return ib
    return None


def _pick_client_inbound(model: ResolvedServerConfig) -> tuple[ResolvedXrayInbound, Any] | None:
    """Берёт первый vless или wg inbound для генерации клиентских артефактов в гольденах."""
    for ib in model.xray_inbounds.values():
        if ib.protocol == "vless" and ib.vless_param.users:
            return ib, ib.vless_param.users[0]
        if ib.protocol == "wg" and ib.wg_param.users:
            return ib, ib.wg_param.users[0]
    return None


def _generate_artifacts(example_dir: Path) -> dict[str, str | dict]:
    """Возвращает словарь {имя_артефакта: содержимое} для example-директории."""
    spec, models = _build(example_dir / "config.yaml")
    if "node" not in models:
        # Нет сервера 'node' (например, mtproxy-classic-direct без xray) — игнорируем xray-артефакты.
        if not models:
            return {}
        # На всякий случай поддержим первый сервер.
        model = next(iter(models.values()))
    else:
        model = models["node"]

    artifacts: dict[str, str | dict] = {}

    if model.xray_inbounds:
        artifacts["xray.config.json"] = generate_xray_config(model, models, spec.pools)

        caddy_inbound = _find_caddy_inbound(model)
        if caddy_inbound is not None:
            artifacts["Caddyfile"] = generate_caddy_config(model, caddy_inbound)

        client = _pick_client_inbound(model)
        if client is not None:
            inbound, user = client
            if inbound.protocol == "vless":
                artifacts["client.link.txt"] = generate_client_link(model, inbound, user)
                artifacts["client.json"] = generate_client_json(model, inbound, user)
            else:  # wg
                artifacts["client.link.txt"] = generate_client_link_wg(model, inbound, user)
                artifacts["client.json"] = generate_client_json_wg(model, inbound, user)

    if model.mtproxy_inbound.mode is not None:
        artifacts["mtproxy.env"] = _mtproxy_env_text(model)
        artifacts["mtproxy.link.txt"] = generate_mtproxy_link(model)
        if model.mtproxy_outbound.mode == "chain" and (example_dir / "sing-box.config.json").exists():
            existing = json.loads((example_dir / "sing-box.config.json").read_text(encoding="utf-8"))
            include_uid = existing["inbounds"][0]["include_uid"][0]
            artifacts["sing-box.config.json"] = _sing_box_payload(model, include_uid)

    return artifacts


def _mtproxy_env_text(model: ResolvedServerConfig) -> str:
    """Перехватываем write_mtproxy_env через временный путь и возвращаем текстовое содержимое."""
    import tempfile

    with tempfile.NamedTemporaryFile("w+", suffix=".env", encoding="utf-8", delete=True) as fh:
        write_mtproxy_env(Path(fh.name), model)
        return Path(fh.name).read_text(encoding="utf-8")


def _sing_box_payload(model: ResolvedServerConfig, include_uid: int) -> dict:
    import tempfile

    with tempfile.NamedTemporaryFile("w+", suffix=".json", encoding="utf-8", delete=True) as fh:
        write_sing_box_config(Path(fh.name), model, include_uid)
        return json.loads(Path(fh.name).read_text(encoding="utf-8"))


def _serialize(name: str, value: str | dict) -> str:
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    if not value.endswith("\n"):
        return value + "\n"
    return value


def _diff(name: str, want: str, got: str) -> str:
    return "".join(
        difflib.unified_diff(
            want.splitlines(keepends=True),
            got.splitlines(keepends=True),
            fromfile=f"a/{name}",
            tofile=f"b/{name}",
        )
    )


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    parser = argparse.ArgumentParser(description="Регенерирует/проверяет golden-артефакты в examples/")
    parser.add_argument("--check", action="store_true", help="Не записывать файлы; exit 1 при дрейфе")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    examples_dir = REPO_ROOT / "examples"
    drift = False
    for example_dir in sorted(p for p in examples_dir.iterdir() if (p / "config.yaml").exists()):
        artifacts = _generate_artifacts(example_dir)
        for name, value in artifacts.items():
            target = example_dir / name
            if not target.exists():
                # Не создаём новые гольдены автоматически — лишь обновляем те, что есть.
                continue
            existing = target.read_text(encoding="utf-8")
            generated = _serialize(name, value)
            if existing == generated:
                continue
            if args.check:
                print(f"DRIFT: {target.relative_to(REPO_ROOT)}")
                print(_diff(str(target.relative_to(REPO_ROOT)), existing, generated))
                drift = True
            else:
                target.write_text(generated, encoding="utf-8")
                print(f"updated: {target.relative_to(REPO_ROOT)}")

    if args.check and drift:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
