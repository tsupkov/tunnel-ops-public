"""Юнит-тесты на структуру выходного xray.config.json (multi-форма)."""

import pytest

from runtime_config_builder import (
    build_merged_server_configs,
    build_resolved_server_configs,
    generate_xray_config,
    normalize_config_tree,
)


_BASE_USER_VLESS = {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"}
_RELAY_USER_VLESS = {"vless_email": "r@x", "vless_uuid": "22222222-2222-2222-2222-222222222222"}
_BASE_REALITY = {
    "private_key": "PRIV",
    "public_key": "PUB",
    "short_id": "aabb",
    "other_dest_port": 443,
    "other_dest_name": "fake",
}
_DEFAULT_LISTEN = {"listen_url": "0.0.0.0", "listen_port": 443}
_SITES = {"fake": "www.example.com"}


def _vless_inbound(users=("u",), mode="raw-reality"):
    return {
        **_DEFAULT_LISTEN,
        "protocol": "vless",
        "vless_param": {"mode": mode, "users": list(users), "reality": dict(_BASE_REALITY)},
    }


def _build(raw):
    spec = normalize_config_tree(raw)
    merged = build_merged_server_configs(spec)
    models = build_resolved_server_configs(spec, merged)
    return spec, models


def _gen(model_name, raw):
    spec, models = _build(raw)
    return generate_xray_config(models[model_name], models, spec.pools)


def _direct_only_config():
    """Минимальный конфиг: один vless inbound + один direct outbound + правило для них."""
    return {
        "users": {"u": _BASE_USER_VLESS},
        "sites": _SITES,
        "servers": {"node": {
            "ip": "1.0.0.1",
            "xray": {
                "inbounds": {"my_in": _vless_inbound()},
                "outbounds": {"my_out": {"mode": "direct"}},
                "rules": [{"inbound": "my_in", "outbound": "my_out"}],
            },
        }},
    }


def _pool_config():
    return {
        "users": {"u": _BASE_USER_VLESS, "relay": _RELAY_USER_VLESS},
        "sites": _SITES,
        "pools": {"p": ["edge"]},
        "servers": {
            "router": {
                "ip": "1.0.0.1",
                "xray": {
                    "inbounds": {"vless_in": _vless_inbound()},
                    "outbounds": {"my_pool": {"mode": "pool", "user_vnext": "relay", "pool_vnext": "p"}},
                    "rules": [{"inbound": "vless_in", "outbound": "my_pool"}],
                },
            },
            "edge": {"ip": "1.0.0.2", "xray": {"inbounds": {"vless_in": _vless_inbound(users=["relay"])}}},
        },
    }


def _node_config():
    return {
        "users": {"u": _BASE_USER_VLESS, "relay": _RELAY_USER_VLESS},
        "sites": _SITES,
        "servers": {
            "router": {
                "ip": "1.0.0.1",
                "xray": {
                    "inbounds": {"vless_in": _vless_inbound()},
                    "outbounds": {"to_de": {"mode": "node", "node": "edge_de", "user_vnext": "relay"}},
                    "rules": [{"inbound": "vless_in", "outbound": "to_de"}],
                },
            },
            "edge_de": {"ip": "1.0.0.2", "xray": {"inbounds": {"vless_in": _vless_inbound(users=["relay"])}}},
        },
    }


# ---------- inbound tag ----------


def test_generate_uses_inbound_tag_from_yaml():
    config = _gen("node", _direct_only_config())
    inbound_tags = [ib["tag"] for ib in config["inbounds"]]
    assert inbound_tags == ["my_in"]


# ---------- block-rule / block-outbound ----------


def test_generate_always_appends_block_rule():
    config = _gen("node", _direct_only_config())
    rules = config["routing"]["rules"]
    assert rules[-1] == {"type": "field", "network": "tcp,udp", "outboundTag": "block"}


def test_generate_always_appends_block_outbound():
    config = _gen("node", _direct_only_config())
    last_outbound = config["outbounds"][-1]
    assert last_outbound == {"tag": "block", "protocol": "blackhole"}


def test_generate_direct_mode_emits_routing():
    """Даже direct-only конфиг имеет routing.rules (как минимум финальный block-rule)."""
    config = _gen("node", _direct_only_config())
    assert "routing" in config
    assert config["routing"]["rules"]


# ---------- balancer ----------


def test_generate_balancer_tag_equals_outbound_tag():
    config = _gen("router", _pool_config())
    balancers = config["routing"]["balancers"]
    assert len(balancers) == 1
    assert balancers[0]["tag"] == "my_pool"


def test_generate_balancer_has_fallback_block():
    config = _gen("router", _pool_config())
    balancers = config["routing"]["balancers"]
    assert balancers[0]["fallbackTag"] == "block"


def test_generate_pool_rule_uses_balancerTag():
    config = _gen("router", _pool_config())
    user_rules = [r for r in config["routing"]["rules"] if r.get("inboundTag") == ["vless_in"]]
    assert len(user_rules) == 1
    assert user_rules[0].get("balancerTag") == "my_pool"
    assert "outboundTag" not in user_rules[0]


# ---------- node mode ----------


def test_generate_node_outbound_uses_outboundTag_not_balancerTag():
    config = _gen("router", _node_config())
    user_rules = [r for r in config["routing"]["rules"] if r.get("inboundTag") == ["vless_in"]]
    assert len(user_rules) == 1
    assert user_rules[0].get("outboundTag") == "to_de"
    assert "balancerTag" not in user_rules[0]
    # При node-режиме pool-балансировщиков нет.
    assert config["routing"]["balancers"] == []
    # node-outbound присутствует с пользовательским тегом.
    tags = [o["tag"] for o in config["outbounds"]]
    assert "to_de" in tags


# ---------- upstream outbounds ----------


def test_generate_upstream_outbounds_prefixed():
    config = _gen("router", _pool_config())
    upstream_tags = [o["tag"] for o in config["outbounds"] if o["tag"].startswith("__upstream__")]
    assert upstream_tags == ["__upstream__edge__relay"]


def test_generate_node_mode_does_not_create_upstream():
    """mode=node не должен порождать __upstream__-outbound (это эксклюзив pool-режима)."""
    config = _gen("router", _node_config())
    upstream_tags = [o["tag"] for o in config["outbounds"] if o["tag"].startswith("__upstream__")]
    assert upstream_tags == []


# ---------- burstObservatory ----------


def test_generate_burst_observatory_skipped_when_no_upstream():
    """Direct-only конфиг не должен порождать секцию burstObservatory (нет upstream-целей)."""
    config = _gen("node", _direct_only_config())
    assert "burstObservatory" not in config


def test_generate_burst_observatory_lists_upstream_tags():
    config = _gen("router", _pool_config())
    assert config["burstObservatory"]["subjectSelector"] == ["__upstream__edge__relay"]


# ---------- wg inbound: per-user peers ----------


def _wg_only_config():
    """Минимальный wg-конфиг с двумя пользователями: каждый со своим ключом."""
    return {
        "users": {
            "alice": {
                "wg_ip": "10.0.0.2",
                "wg_private_key": "ALICE_PRIV",
                "wg_public_key": "ALICE_PUB",
            },
            "bob": {
                "wg_ip": "10.0.0.3",
                "wg_private_key": "BOB_PRIV",
                "wg_public_key": "BOB_PUB",
            },
        },
        "servers": {"node": {
            "ip": "1.0.0.1",
            "xray": {
                "inbounds": {"wg_in": {
                    "listen_url": "0.0.0.0",
                    "listen_port": 51820,
                    "protocol": "wg",
                    "wg_param": {
                        "private_key_server": "SERVER_PRIV",
                        "public_key_server": "SERVER_PUB",
                        "mtu": 1420,
                        "users": ["alice", "bob"],
                    },
                }},
                "outbounds": {"direct_out": {"mode": "direct"}},
                "rules": [{"inbound": "wg_in", "outbound": "direct_out"}],
            },
        }},
    }


def test_generate_wg_peer_per_user_in_order():
    config = _gen("node", _wg_only_config())
    wg_inbound = next(ib for ib in config["inbounds"] if ib["tag"] == "wg_in")
    peers = wg_inbound["settings"]["peers"]
    assert peers == [
        {"publicKey": "ALICE_PUB", "allowedIPs": ["10.0.0.2/32"]},
        {"publicKey": "BOB_PUB",   "allowedIPs": ["10.0.0.3/32"]},
    ]


def test_generate_wg_missing_user_public_key_raises():
    raw = _wg_only_config()
    raw["users"]["alice"]["wg_public_key"] = None
    with pytest.raises(ValueError, match="users.alice.wg_public_key"):
        _gen("node", raw)
