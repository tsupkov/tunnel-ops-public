from runtime_config_builder import normalize_config_tree, build_merged_server_configs


def _build_merged(raw: dict):
    spec = normalize_config_tree(raw)
    return build_merged_server_configs(spec)


# --- per-key merge ---------------------------------------------------------


def test_defaults_inbounds_per_key_merge():
    """Defaults задаёт inbound 'main' с listen_port=443; server упоминает тот же ключ
    и добавляет protocol — поля смерджены field-by-field."""
    raw = {
        "defaults": {
            "xray": {"inbounds": {"main": {"listen_port": 443}}},
        },
        "users": {"u": {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"}},
        "servers": {"node": {"xray": {"inbounds": {"main": {"protocol": "vless", "vless_param": {"users": ["u"]}}}}}},
    }
    merged = _build_merged(raw)
    main = merged["node"].xray.inbounds["main"]
    assert main.listen_port == 443
    assert main.protocol == "vless"
    assert main.vless_param.users == ["u"]


def test_defaults_outbounds_opt_in_via_null():
    """Server явно opt-in'ит outbound через `shared:` (null-значение) — все поля
    наследуются из defaults."""
    raw = {
        "defaults": {"xray": {"outbounds": {"shared": {"mode": "direct"}}}},
        "users": {"u": {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"}},
        "servers": {"node": {"xray": {"outbounds": {"shared": None}}}},
    }
    merged = _build_merged(raw)
    assert merged["node"].xray.outbounds["shared"].mode == "direct"


def test_server_inbounds_extends_defaults_inbounds():
    """Server упоминает 'main' (opt-in из defaults) и добавляет server-only 'extra'."""
    raw = {
        "defaults": {"xray": {"inbounds": {"main": {"listen_port": 443}}}},
        "users": {"u": {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"}},
        "servers": {
            "node": {"xray": {"inbounds": {"main": None, "extra": {"listen_port": 8443}}}},
        },
    }
    merged = _build_merged(raw)
    inbounds = merged["node"].xray.inbounds
    assert set(inbounds.keys()) == {"main", "extra"}
    assert inbounds["main"].listen_port == 443
    assert inbounds["extra"].listen_port == 8443


def test_defaults_only_keys_do_not_propagate():
    """Тег объявлен только в defaults — серверы, не упомянувшие его, НЕ получают его в merged-конфиге."""
    raw = {
        "defaults": {"xray": {"inbounds": {"shared": {"listen_port": 443}}}},
        "users": {"u": {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"}},
        "servers": {"a": {}, "b": {}},
    }
    merged = _build_merged(raw)
    assert merged["a"].xray.inbounds == {}
    assert merged["b"].xray.inbounds == {}


def test_opt_in_via_null_inbound_value():
    """`<tag>: null` — это валидный opt-in: тег попадает в merged-конфиг со всеми
    полями из defaults."""
    raw = {
        "defaults": {
            "xray": {
                "inbounds": {
                    "vless_in": {
                        "listen_url": "0.0.0.0",
                        "listen_port": 443,
                        "protocol": "vless",
                    }
                }
            }
        },
        "users": {"u": {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"}},
        "servers": {"node": {"xray": {"inbounds": {"vless_in": None}}}},
    }
    merged = _build_merged(raw)
    inbound = merged["node"].xray.inbounds["vless_in"]
    assert inbound.listen_url == "0.0.0.0"
    assert inbound.listen_port == 443
    assert inbound.protocol == "vless"


def test_selective_opt_in_excludes_other_defaults_tags():
    """Defaults содержит несколько тегов — server upt-in'ит только один, остальные не попадают."""
    raw = {
        "defaults": {
            "xray": {
                "inbounds": {
                    "vless_in": {"listen_port": 443, "protocol": "vless"},
                    "wg_in": {"listen_port": 51820, "protocol": "wg"},
                    "socks_in": {"listen_port": 1080, "protocol": "socks"},
                }
            }
        },
        "users": {"u": {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"}},
        "servers": {"node": {"xray": {"inbounds": {"wg_in": None}}}},
    }
    merged = _build_merged(raw)
    assert set(merged["node"].xray.inbounds.keys()) == {"wg_in"}
    assert merged["node"].xray.inbounds["wg_in"].listen_port == 51820


# --- field-by-field merge внутри одного ключа -----------------------------


def test_partial_override_preserves_siblings_in_same_inbound():
    """Defaults задаёт reality.private_key/public_key; server для того же inbound меняет short_id."""
    raw = {
        "defaults": {
            "xray": {
                "inbounds": {
                    "main": {
                        "vless_param": {
                            "reality": {
                                "private_key": "PRIV",
                                "public_key": "PUB",
                                "short_id": "aabbccdd",
                            }
                        }
                    }
                }
            }
        },
        "users": {"u": {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"}},
        "servers": {
            "node": {
                "xray": {
                    "inbounds": {
                        "main": {"vless_param": {"reality": {"short_id": "11223344"}}},
                    }
                }
            }
        },
    }
    merged = _build_merged(raw)
    reality = merged["node"].xray.inbounds["main"].vless_param.reality
    assert reality.short_id == "11223344"
    assert reality.private_key == "PRIV"
    assert reality.public_key == "PUB"


def test_server_overrides_default_in_same_field():
    raw = {
        "defaults": {"xray": {"inbounds": {"main": {"listen_port": 443}}}},
        "users": {"u": {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"}},
        "servers": {"node": {"xray": {"inbounds": {"main": {"listen_port": 8443}}}}},
    }
    merged = _build_merged(raw)
    assert merged["node"].xray.inbounds["main"].listen_port == 8443


def test_empty_defaults_ok():
    raw = {
        "users": {"u": {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"}},
        "servers": {"node": {"ip": "1.2.3.4"}},
    }
    merged = _build_merged(raw)
    assert merged["node"].ip == "1.2.3.4"
    assert merged["node"].xray.inbounds == {}
    assert merged["node"].xray.outbounds == {}
    assert merged["node"].xray.rules == []
