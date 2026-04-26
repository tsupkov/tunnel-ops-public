import json
from pathlib import Path

import pytest
import yaml

from runtime_config_builder import (
    _find_caddy_inbound,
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
    write_mtproxy_env,
    write_sing_box_config,
)

EXAMPLES_DIR = Path(__file__).parent.parent.parent / "examples"
EXAMPLES = sorted(p for p in EXAMPLES_DIR.iterdir() if (p / "config.yaml").exists())


def _build_models(config_path: Path):
    raw = yaml.safe_load(config_path.read_text())
    spec = normalize_config_tree(raw)
    merged = build_merged_server_configs(spec)
    models = build_resolved_server_configs(spec, merged)
    return spec, models


def _pick_client_inbound(model):
    """Возвращает первый vless или wg inbound с пользователями (для гольденов клиентов)."""
    for ib in model.xray_inbounds.values():
        if ib.protocol == "vless" and ib.vless_param.users:
            return ib, ib.vless_param.users[0]
        if ib.protocol == "wg" and ib.wg_param.users:
            return ib, ib.wg_param.users[0]
    return None


@pytest.mark.parametrize("example_dir", EXAMPLES, ids=lambda p: p.name)
def test_golden(example_dir: Path, tmp_path: Path):
    spec, models = _build_models(example_dir / "config.yaml")
    if "node" not in models:
        return
    model = models["node"]

    if (example_dir / "xray.config.json").exists():
        result = generate_xray_config(model, models, spec.pools)
        expected = json.loads((example_dir / "xray.config.json").read_text())
        assert result == expected

    if (example_dir / "Caddyfile").exists():
        caddy_inbound = _find_caddy_inbound(model)
        assert caddy_inbound is not None, "Caddyfile есть, но vless-inbound с has_caddy=True не найден"
        result = generate_caddy_config(model, caddy_inbound)
        expected = (example_dir / "Caddyfile").read_text()
        assert result == expected

    if (example_dir / "client.link.txt").exists() or (example_dir / "client.json").exists():
        client = _pick_client_inbound(model)
        assert client is not None
        inbound, user = client
        if inbound.protocol == "wg":
            if (example_dir / "client.link.txt").exists():
                result = generate_client_link_wg(model, inbound, user)
                expected = (example_dir / "client.link.txt").read_text().strip()
                assert result == expected
            if (example_dir / "client.json").exists():
                result = generate_client_json_wg(model, inbound, user)
                expected = json.loads((example_dir / "client.json").read_text())
                assert result == expected
        else:
            if (example_dir / "client.link.txt").exists():
                result = generate_client_link(model, inbound, user)
                expected = (example_dir / "client.link.txt").read_text().strip()
                assert result == expected
            if (example_dir / "client.json").exists():
                result = generate_client_json(model, inbound, user)
                expected = json.loads((example_dir / "client.json").read_text())
                assert result == expected

    if (example_dir / "mtproxy.env").exists():
        out = tmp_path / "mtproxy.env"
        write_mtproxy_env(out, model)
        assert out.read_text() == (example_dir / "mtproxy.env").read_text()

    if (example_dir / "mtproxy.link.txt").exists():
        result = generate_mtproxy_link(model)
        expected = (example_dir / "mtproxy.link.txt").read_text().strip()
        assert result == expected

    if (example_dir / "sing-box.config.json").exists():
        expected = json.loads((example_dir / "sing-box.config.json").read_text())
        include_uid = expected["inbounds"][0]["include_uid"][0]
        out = tmp_path / "sing-box.config.json"
        write_sing_box_config(out, model, include_uid)
        assert json.loads(out.read_text()) == expected
