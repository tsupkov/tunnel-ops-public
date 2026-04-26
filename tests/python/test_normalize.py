import copy

import pytest

from runtime_config_builder import normalize_config_tree, ConfigTree


# Минимальный валидный inbound для использования в тестовых конфигах.
_VLESS_INBOUND_MIN = {
    "protocol": "vless",
    "vless_param": {"users": ["u"]},
}

_WG_INBOUND_MIN = {
    "protocol": "wg",
    "wg_param": {
        "private_key_server": "PRIV",
        "public_key_server": "PUB_S",
        "mtu": 1420,
        "users": ["u"],
    },
}


def _conf(servers=None, defaults=None, users=None, **extra):
    """Собирает базовый конфиг с заданными секциями (None — секция отсутствует)."""
    raw: dict = {}
    if defaults is not None:
        raw["defaults"] = defaults
    raw["users"] = users if users is not None else {
        "u": {"vless_email": "u@example.com", "vless_uuid": "11111111-1111-1111-1111-111111111111"}
    }
    raw["servers"] = servers if servers is not None else {"node": {}}
    raw.update(extra)
    return raw


def test_empty_config_ok():
    result = normalize_config_tree({})
    assert isinstance(result, ConfigTree)
    assert result.users == {}
    assert result.servers == {}


def test_unknown_root_key_raises():
    with pytest.raises(ValueError, match="extra_key"):
        normalize_config_tree({"extra_key": "value"})


# --- users -----------------------------------------------------------------


def test_user_with_no_params_ok():
    result = normalize_config_tree({"users": {"u": {}}})
    assert result.users["u"].vless_email is None
    assert result.users["u"].vless_uuid is None
    assert result.users["u"].wg_ip is None


def test_user_with_only_vless_params_ok():
    raw = {"users": {"u": {"vless_email": "u@example.com", "vless_uuid": "11111111-1111-1111-1111-111111111111"}}}
    result = normalize_config_tree(raw)
    assert result.users["u"].vless_email == "u@example.com"
    assert result.users["u"].vless_uuid == "11111111-1111-1111-1111-111111111111"


def test_user_with_only_wg_ip_ok():
    raw = {"users": {"u": {"wg_ip": "10.0.0.2"}}}
    result = normalize_config_tree(raw)
    assert result.users["u"].wg_ip == "10.0.0.2"


def test_user_with_wg_keys_ok():
    raw = {"users": {"u": {
        "wg_ip": "10.0.0.2",
        "wg_private_key": "PRIV_C",
        "wg_public_key": "PUB_C",
    }}}
    result = normalize_config_tree(raw)
    assert result.users["u"].wg_private_key == "PRIV_C"
    assert result.users["u"].wg_public_key == "PUB_C"


def test_user_unknown_field_raises():
    raw = {"users": {"u": {"wg_extra": "x"}}}
    with pytest.raises(ValueError, match="wg_extra"):
        normalize_config_tree(raw)


def test_user_old_email_key_raises():
    raw = {"users": {"u": {"email": "u@example.com"}}}
    with pytest.raises(ValueError, match="email"):
        normalize_config_tree(raw)


def test_user_old_uuid_key_raises():
    raw = {"users": {"u": {"uuid": "11111111-1111-1111-1111-111111111111"}}}
    with pytest.raises(ValueError, match="uuid"):
        normalize_config_tree(raw)


# --- legacy-singular detection (миграционная подсказка) ---------------------


def test_singular_inbound_in_server_raises_with_migration_hint():
    raw = _conf(servers={"node": {"xray": {"inbound": {"listen_port": 443}}}})
    with pytest.raises(ValueError, match="migrate_yaml.py"):
        normalize_config_tree(raw)


def test_singular_outbound_in_server_raises_with_migration_hint():
    raw = _conf(servers={"node": {"xray": {"outbound": {"mode": "direct"}}}})
    with pytest.raises(ValueError, match="migrate_yaml.py"):
        normalize_config_tree(raw)


def test_singular_inbound_in_defaults_raises_with_migration_hint():
    raw = _conf(defaults={"xray": {"inbound": {"listen_port": 443}}})
    with pytest.raises(ValueError, match="migrate_yaml.py"):
        normalize_config_tree(raw)


# --- multi-форма парсинга ---------------------------------------------------


def test_multi_inbounds_parsed():
    raw = _conf(servers={"node": {"xray": {"inbounds": {"vless_in": _VLESS_INBOUND_MIN}}}})
    result = normalize_config_tree(raw)
    inbounds = result.servers["node"].xray.inbounds
    assert "vless_in" in inbounds
    assert inbounds["vless_in"].protocol == "vless"
    assert inbounds["vless_in"].vless_param.users == ["u"]


def test_multi_outbounds_parsed():
    raw = _conf(servers={"node": {"xray": {"outbounds": {"direct_out": {"mode": "direct"}}}}})
    result = normalize_config_tree(raw)
    outbounds = result.servers["node"].xray.outbounds
    assert "direct_out" in outbounds
    assert outbounds["direct_out"].mode == "direct"


def test_multi_rules_parsed():
    raw = _conf(servers={"node": {
        "xray": {
            "inbounds": {"vless_in": _VLESS_INBOUND_MIN},
            "outbounds": {"direct_out": {"mode": "direct"}},
            "rules": [{"inbound": "vless_in", "outbound": "direct_out"}],
        }
    }})
    result = normalize_config_tree(raw)
    rules = result.servers["node"].xray.rules
    assert len(rules) == 1
    assert rules[0].inbound == "vless_in"
    assert rules[0].outbound == "direct_out"
    assert rules[0].match is None


# --- match -----------------------------------------------------------------


def test_match_users_only_field_allowed():
    raw = _conf(servers={"node": {
        "xray": {
            "inbounds": {"vless_in": _VLESS_INBOUND_MIN},
            "outbounds": {"direct_out": {"mode": "direct"}},
            "rules": [{
                "inbound": "vless_in",
                "match": {"sourceIP": ["10.0.0.0/8"]},
                "outbound": "direct_out",
            }],
        }
    }})
    with pytest.raises(ValueError, match="sourceIP"):
        normalize_config_tree(raw)


def test_match_empty_users_raises():
    raw = _conf(servers={"node": {
        "xray": {
            "inbounds": {"vless_in": _VLESS_INBOUND_MIN},
            "outbounds": {"direct_out": {"mode": "direct"}},
            "rules": [{"inbound": "vless_in", "match": {"users": []}, "outbound": "direct_out"}],
        }
    }})
    with pytest.raises(ValueError, match="users"):
        normalize_config_tree(raw)


# --- outbound mode-валидация -----------------------------------------------


def test_outbound_mode_route_raises():
    # mode='route' выпилен — должен ловиться enum-валидацией
    raw = _conf(servers={"node": {"xray": {"outbounds": {"x": {"mode": "route"}}}}})
    with pytest.raises(ValueError, match="mode"):
        normalize_config_tree(raw)


def test_outbound_mode_node_requires_node_field():
    raw = _conf(servers={"node": {
        "xray": {"outbounds": {"x": {"mode": "node", "user_vnext": "u"}}}
    }})
    with pytest.raises(ValueError, match="node"):
        normalize_config_tree(raw)


def test_outbound_mode_node_requires_user_vnext():
    raw = _conf(servers={"node": {
        "xray": {"outbounds": {"x": {"mode": "node", "node": "other"}}}
    }})
    with pytest.raises(ValueError, match="user_vnext"):
        normalize_config_tree(raw)


def test_outbound_mode_pool_requires_pool_vnext():
    raw = _conf(servers={"node": {
        "xray": {"outbounds": {"x": {"mode": "pool", "user_vnext": "u"}}}
    }})
    with pytest.raises(ValueError, match="pool_vnext"):
        normalize_config_tree(raw)


def test_outbound_mode_pool_forbids_node():
    raw = _conf(servers={"node": {
        "xray": {"outbounds": {"x": {"mode": "pool", "user_vnext": "u", "pool_vnext": "p", "node": "other"}}}
    }})
    with pytest.raises(ValueError, match="node"):
        normalize_config_tree(raw)


def test_outbound_mode_direct_forbids_user_vnext():
    raw = _conf(servers={"node": {
        "xray": {"outbounds": {"x": {"mode": "direct", "user_vnext": "u"}}}
    }})
    with pytest.raises(ValueError, match="user_vnext"):
        normalize_config_tree(raw)


def test_outbound_mode_direct_forbids_node():
    raw = _conf(servers={"node": {
        "xray": {"outbounds": {"x": {"mode": "direct", "node": "other"}}}
    }})
    with pytest.raises(ValueError, match="node"):
        normalize_config_tree(raw)


# --- tag-grammar и зарезервированные теги ----------------------------------


def test_outbound_block_tag_reserved():
    raw = _conf(servers={"node": {"xray": {"outbounds": {"block": {"mode": "direct"}}}}})
    with pytest.raises(ValueError, match="зарезервирован"):
        normalize_config_tree(raw)


def test_outbound_direct_tag_reserved():
    raw = _conf(servers={"node": {"xray": {"outbounds": {"direct": {"mode": "direct"}}}}})
    with pytest.raises(ValueError, match="зарезервирован"):
        normalize_config_tree(raw)


def test_inbound_upstream_prefix_reserved():
    raw = _conf(servers={"node": {"xray": {"inbounds": {"__upstream__foo": _VLESS_INBOUND_MIN}}}})
    with pytest.raises(ValueError, match="__upstream__"):
        normalize_config_tree(raw)


def test_tag_grammar_invalid_chars_raises():
    raw = _conf(servers={"node": {"xray": {"inbounds": {"vless.in": _VLESS_INBOUND_MIN}}}})
    with pytest.raises(ValueError, match="грамматике"):
        normalize_config_tree(raw)


def test_tag_grammar_too_long_raises():
    long_tag = "a" * 65
    raw = _conf(servers={"node": {"xray": {"inbounds": {long_tag: _VLESS_INBOUND_MIN}}}})
    with pytest.raises(ValueError, match="грамматике"):
        normalize_config_tree(raw)


def test_tag_grammar_starts_with_digit_raises():
    raw = _conf(servers={"node": {"xray": {"inbounds": {"1in": _VLESS_INBOUND_MIN}}}})
    with pytest.raises(ValueError, match="грамматике"):
        normalize_config_tree(raw)


# --- rules -----------------------------------------------------------------


def test_rule_inbound_required():
    raw = _conf(servers={"node": {
        "xray": {
            "inbounds": {"vless_in": _VLESS_INBOUND_MIN},
            "outbounds": {"direct_out": {"mode": "direct"}},
            "rules": [{"outbound": "direct_out"}],
        }
    }})
    with pytest.raises(ValueError, match="inbound"):
        normalize_config_tree(raw)


def test_rule_outbound_required():
    raw = _conf(servers={"node": {
        "xray": {
            "inbounds": {"vless_in": _VLESS_INBOUND_MIN},
            "outbounds": {"direct_out": {"mode": "direct"}},
            "rules": [{"inbound": "vless_in"}],
        }
    }})
    with pytest.raises(ValueError, match="outbound"):
        normalize_config_tree(raw)


# --- defaults --------------------------------------------------------------


def test_defaults_rules_raises():
    raw = _conf(defaults={"xray": {"rules": []}})
    with pytest.raises(ValueError, match="rules"):
        normalize_config_tree(raw)


def test_defaults_inbounds_allowed():
    raw = _conf(defaults={"xray": {"inbounds": {"shared_in": _VLESS_INBOUND_MIN}}})
    result = normalize_config_tree(raw)
    assert "shared_in" in result.defaults.xray.inbounds


def test_defaults_outbounds_allowed():
    raw = _conf(defaults={"xray": {"outbounds": {"shared_out": {"mode": "direct"}}}})
    result = normalize_config_tree(raw)
    assert result.defaults.xray.outbounds["shared_out"].mode == "direct"


# --- vless-параметры (mode/protocol валидация) -----------------------------


def test_invalid_xray_inbound_protocol():
    raw = _conf(defaults={"xray": {"inbounds": {"main": {"protocol": "bad"}}}})
    with pytest.raises(ValueError, match="protocol"):
        normalize_config_tree(raw)


def test_invalid_xray_inbound_mode():
    raw = _conf(defaults={"xray": {"inbounds": {"main": {"vless_param": {"mode": "bad"}}}}})
    with pytest.raises(ValueError, match="mode"):
        normalize_config_tree(raw)


def test_bool_not_int_for_port():
    raw = _conf(defaults={"xray": {"inbounds": {"main": {"listen_port": True}}}})
    with pytest.raises(ValueError, match="listen_port"):
        normalize_config_tree(raw)


# --- mtproxy --------------------------------------------------------------


def test_invalid_mtproxy_inbound_mode():
    raw = _conf(defaults={"mtproxy": {"inbound": {"mode": "bad"}}})
    with pytest.raises(ValueError, match="mode"):
        normalize_config_tree(raw)


def test_invalid_mtproxy_outbound_mode():
    raw = _conf(defaults={"mtproxy": {"outbound": {"mode": "bad"}}})
    with pytest.raises(ValueError, match="mode"):
        normalize_config_tree(raw)


# --- wg-параметры ----------------------------------------------------------


_BASE_WG_SERVER = _conf(
    servers={"node": {"xray": {"inbounds": {"wg_in": _WG_INBOUND_MIN}}}},
    users={"u": {"wg_ip": "10.0.0.2"}},
)


def test_wg_protocol_accepted():
    result = normalize_config_tree(_BASE_WG_SERVER)
    assert result.servers["node"].xray.inbounds["wg_in"].protocol == "wg"


def test_wg_param_fields_parsed():
    result = normalize_config_tree(_BASE_WG_SERVER)
    wg = result.servers["node"].xray.inbounds["wg_in"].wg_param
    assert wg.private_key_server == "PRIV"
    assert wg.public_key_server == "PUB_S"
    assert wg.mtu == 1420
    assert wg.users == ["u"]


def test_wg_param_rejects_legacy_private_key_client():
    raw = copy.deepcopy(_BASE_WG_SERVER)
    raw["servers"]["node"]["xray"]["inbounds"]["wg_in"]["wg_param"]["private_key_client"] = "x"
    with pytest.raises(ValueError, match="private_key_client"):
        normalize_config_tree(raw)


def test_wg_param_rejects_legacy_public_key_client():
    raw = copy.deepcopy(_BASE_WG_SERVER)
    raw["servers"]["node"]["xray"]["inbounds"]["wg_in"]["wg_param"]["public_key_client"] = "x"
    with pytest.raises(ValueError, match="public_key_client"):
        normalize_config_tree(raw)


def test_wg_param_mtu_bool_raises():
    raw = copy.deepcopy(_BASE_WG_SERVER)
    raw["servers"]["node"]["xray"]["inbounds"]["wg_in"]["wg_param"]["mtu"] = True
    with pytest.raises(ValueError, match="mtu"):
        normalize_config_tree(raw)


def test_wg_param_unknown_key_raises():
    raw = copy.deepcopy(_BASE_WG_SERVER)
    raw["servers"]["node"]["xray"]["inbounds"]["wg_in"]["wg_param"]["unknown_field"] = "x"
    with pytest.raises(ValueError, match="unknown_field"):
        normalize_config_tree(raw)


def test_wg_param_users_parsed():
    raw = copy.deepcopy(_BASE_WG_SERVER)
    raw["servers"]["node"]["xray"]["inbounds"]["wg_in"]["wg_param"]["users"] = ["u", "u"]
    result = normalize_config_tree(raw)
    assert result.servers["node"].xray.inbounds["wg_in"].wg_param.users == ["u", "u"]
