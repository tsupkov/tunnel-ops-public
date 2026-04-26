"""Тесты резолвера, валидатора ссылок и CLI-дизамбигуации (multi-форма xray)."""

import argparse

import pytest

from runtime_config_builder import (
    UserEntry,
    build_merged_server_configs,
    build_resolved_server_configs,
    command_get,
    generate_xray_config,
    normalize_config_tree,
    select_inbound_user_pair,
)


# ---------- helpers ----------

_BASE_USER_VLESS = {
    "vless_email": "u@example.com",
    "vless_uuid": "11111111-1111-1111-1111-111111111111",
}
_RELAY_USER_VLESS = {
    "vless_email": "relay@example.com",
    "vless_uuid": "22222222-2222-2222-2222-222222222222",
}
_BASE_REALITY = {
    "private_key": "PRIV",
    "public_key": "PUB",
    "short_id": "aabb",
    "other_dest_port": 443,
}
_DEFAULT_LISTEN = {"listen_url": "0.0.0.0", "listen_port": 443}


def _vless_inbound(users=("u",), mode="raw-reality", reality=None):
    return {
        **_DEFAULT_LISTEN,
        "protocol": "vless",
        "vless_param": {
            "mode": mode,
            "users": list(users),
            "reality": reality or dict(_BASE_REALITY),
        },
    }


def _wg_inbound(users=("u",)):
    return {
        **_DEFAULT_LISTEN,
        "protocol": "wg",
        "wg_param": {
            "private_key_server": "PRIV_S",
            "public_key_server": "PUB_S",
            "mtu": 1420,
            "users": list(users),
        },
    }


def _build_resolved(raw):
    spec = normalize_config_tree(raw)
    merged = build_merged_server_configs(spec)
    return spec, build_resolved_server_configs(spec, merged)


# ---------- inbound/outbound resolution ----------


def test_opt_in_inbound_from_defaults_resolves_end_to_end():
    """End-to-end: defaults содержит wg_in и vless_in, два сервера opt-in'ятся
    каждый только на один тег — в resolved-моделях каждый видит ровно свой."""
    raw = {
        "users": {
            "u": {**_BASE_USER_VLESS, "wg_ip": "10.0.0.2"},
        },
        "servers": {
            "vless_node": {
                "xray": {
                    "inbounds": {
                        # Opt-in с переопределениями — наследуются listen_url/listen_port/protocol из defaults.
                        "vless_in": {
                            "vless_param": {
                                "mode": "raw-reality",
                                "users": ["u"],
                                "reality": dict(_BASE_REALITY),
                            }
                        },
                    },
                },
            },
            "wg_node": {
                "xray": {
                    "inbounds": {
                        # Opt-in без переопределений — все поля из defaults.
                        "wg_in": None,
                    },
                },
            },
        },
        "defaults": {
            "xray": {
                "inbounds": {
                    "vless_in": {
                        "listen_url": "0.0.0.0",
                        "listen_port": 443,
                        "protocol": "vless",
                    },
                    "wg_in": _wg_inbound(users=["u"]),
                },
            },
        },
    }
    _, models = _build_resolved(raw)
    # vless_node видит только vless_in.
    assert set(models["vless_node"].xray_inbounds.keys()) == {"vless_in"}
    # wg_node видит только wg_in (vless_in из defaults НЕ унаследован).
    assert set(models["wg_node"].xray_inbounds.keys()) == {"wg_in"}
    assert models["wg_node"].xray_inbounds["wg_in"].listen_port == 443


def test_user_reference_resolves_in_inbound():
    raw = {
        "users": {"alice": {"vless_email": "alice@x", "vless_uuid": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"}},
        "servers": {"node": {"xray": {"inbounds": {"vless_in": _vless_inbound(users=["alice"])}}}},
    }
    _, models = _build_resolved(raw)
    users = models["node"].xray_inbounds["vless_in"].vless_param.users
    assert len(users) == 1
    assert isinstance(users[0], UserEntry)
    assert users[0].name == "alice"


def test_site_alias_resolves():
    raw = {
        "users": {"u": _BASE_USER_VLESS},
        "sites": {"my_site": "www.example.com"},
        "servers": {"node": {"xray": {"inbounds": {
            "vless_in": _vless_inbound(reality={**_BASE_REALITY, "other_dest_name": "my_site"}),
        }}}},
    }
    _, models = _build_resolved(raw)
    assert models["node"].xray_inbounds["vless_in"].vless_param.reality.other_dest_host == "www.example.com"


def test_inbound_tag_propagated_to_resolved():
    raw = {
        "users": {"u": _BASE_USER_VLESS},
        "servers": {"node": {"xray": {"inbounds": {"vless_in": _vless_inbound()}}}},
    }
    _, models = _build_resolved(raw)
    assert models["node"].xray_inbounds["vless_in"].tag == "vless_in"


def test_outbound_tag_propagated_to_resolved():
    raw = {
        "users": {"u": _BASE_USER_VLESS},
        "servers": {"node": {"xray": {"outbounds": {"my_out": {"mode": "direct"}}}}},
    }
    _, models = _build_resolved(raw)
    assert models["node"].xray_outbounds["my_out"].tag == "my_out"


def test_multi_inbound_vless_and_wg_resolved():
    raw = {
        "users": {"u": {**_BASE_USER_VLESS, "wg_ip": "10.0.0.2"}},
        "servers": {"router": {
            "xray": {
                "inbounds": {
                    "router_vless": _vless_inbound(),
                    "router_wg": _wg_inbound(),
                },
            }
        }},
    }
    _, models = _build_resolved(raw)
    inbounds = models["router"].xray_inbounds
    assert set(inbounds) == {"router_vless", "router_wg"}
    assert inbounds["router_vless"].protocol == "vless"
    assert inbounds["router_wg"].protocol == "wg"


# ---------- outbound mode=node ----------


def test_outbound_mode_node_resolves():
    raw = {
        "users": {"u": _BASE_USER_VLESS, "relay": _RELAY_USER_VLESS},
        "servers": {
            "router": {
                "ip": "1.0.0.1",
                "xray": {
                    "inbounds": {"vless_in": _vless_inbound()},
                    "outbounds": {"to_de": {"mode": "node", "node": "edge_de", "user_vnext": "relay"}},
                },
            },
            "edge_de": {
                "ip": "1.0.0.2",
                "xray": {"inbounds": {"vless_in": _vless_inbound(users=["relay"])}},
            },
        },
    }
    _, models = _build_resolved(raw)
    assert models["router"].xray_outbounds["to_de"].node == "edge_de"
    assert models["router"].xray_outbounds["to_de"].user_vnext.name == "relay"


def test_node_unknown_server_raises():
    raw = {
        "users": {"u": _BASE_USER_VLESS, "relay": _RELAY_USER_VLESS},
        "servers": {"router": {"xray": {"outbounds": {
            "x": {"mode": "node", "node": "missing", "user_vnext": "relay"},
        }}}},
    }
    with pytest.raises(ValueError, match="missing"):
        _build_resolved(raw)


def test_node_self_loop_raises():
    raw = {
        "users": {"u": _BASE_USER_VLESS, "relay": _RELAY_USER_VLESS},
        "servers": {"router": {
            "ip": "1.0.0.1",
            "xray": {
                "inbounds": {"vless_in": _vless_inbound(users=["u", "relay"])},
                "outbounds": {"loop": {"mode": "node", "node": "router", "user_vnext": "relay"}},
            },
        }},
    }
    with pytest.raises(ValueError, match="цикл"):
        _build_resolved(raw)


def test_cycle_via_node():
    raw = {
        "users": {"u": _BASE_USER_VLESS, "relay": _RELAY_USER_VLESS},
        "servers": {
            "a": {
                "ip": "1.0.0.1",
                "xray": {
                    "inbounds": {"vless_in": _vless_inbound(users=["u", "relay"])},
                    "outbounds": {"to_b": {"mode": "node", "node": "b", "user_vnext": "relay"}},
                },
            },
            "b": {
                "ip": "1.0.0.2",
                "xray": {
                    "inbounds": {"vless_in": _vless_inbound(users=["u", "relay"])},
                    "outbounds": {"to_a": {"mode": "node", "node": "a", "user_vnext": "relay"}},
                },
            },
        },
    }
    with pytest.raises(ValueError, match="цикл"):
        _build_resolved(raw)


# ---------- pool/balancer ----------


def test_pool_members_resolve():
    raw = {
        "users": {"u": _BASE_USER_VLESS, "relay": _RELAY_USER_VLESS},
        "pools": {"my_pool": ["up1", "up2"]},
        "servers": {
            "node": {
                "ip": "1.0.0.1",
                "xray": {
                    "inbounds": {"vless_in": _vless_inbound()},
                    "outbounds": {"my_out": {"mode": "pool", "user_vnext": "relay", "pool_vnext": "my_pool"}},
                },
            },
            "up1": {"ip": "1.0.0.2", "xray": {"inbounds": {"vless_in": _vless_inbound(users=["relay"])}}},
            "up2": {"ip": "1.0.0.3", "xray": {"inbounds": {"vless_in": _vless_inbound(users=["relay"])}}},
        },
    }
    _, models = _build_resolved(raw)
    assert models["node"].xray_outbounds["my_out"].pool_vnext_servers == ["up1", "up2"]


def test_cycle_detection_via_pool_raises():
    raw = {
        "users": {"u": _BASE_USER_VLESS, "relay": _RELAY_USER_VLESS},
        "pools": {"pool_a": ["node_b"], "pool_b": ["node_a"]},
        "servers": {
            "node_a": {
                "ip": "1.0.0.1",
                "xray": {
                    "inbounds": {"vless_in": _vless_inbound(users=["u", "relay"])},
                    "outbounds": {"o": {"mode": "pool", "user_vnext": "relay", "pool_vnext": "pool_a"}},
                },
            },
            "node_b": {
                "ip": "1.0.0.2",
                "xray": {
                    "inbounds": {"vless_in": _vless_inbound(users=["u", "relay"])},
                    "outbounds": {"o": {"mode": "pool", "user_vnext": "u", "pool_vnext": "pool_b"}},
                },
            },
        },
    }
    with pytest.raises(ValueError, match="цикл"):
        _build_resolved(raw)


# ---------- ссылочная целостность ----------


def test_missing_user_raises():
    raw = {
        "users": {"u": _BASE_USER_VLESS},
        "servers": {"node": {"xray": {"inbounds": {"vless_in": _vless_inbound(users=["nonexistent"])}}}},
    }
    with pytest.raises(ValueError, match="nonexistent"):
        _build_resolved(raw)


def test_missing_user_vnext_raises():
    raw = {
        "users": {"u": _BASE_USER_VLESS},
        "servers": {"node": {"xray": {"outbounds": {
            "x": {"mode": "node", "node": "node", "user_vnext": "phantom"},
        }}}},
    }
    with pytest.raises(ValueError, match="phantom"):
        _build_resolved(raw)


def test_two_caddy_inbounds_raises():
    caddy_reality = {**_BASE_REALITY, "caddy_dest_addr": "127.0.0.1", "caddy_dest_port": 8443, "caddy_dest_name": "site"}
    raw = {
        "users": {"u": _BASE_USER_VLESS},
        "sites": {"site": "www.example.com"},
        "servers": {"node": {
            "caddy": {"site_root": "/srv/site"},
            "xray": {"inbounds": {
                "first":  _vless_inbound(mode="raw-reality-caddy",  reality=caddy_reality),
                "second": _vless_inbound(mode="xhttp-reality-caddy", reality=caddy_reality),
            }},
        }},
    }
    with pytest.raises(ValueError, match="caddy"):
        _build_resolved(raw)


# ---------- rules ----------


def test_rule_unknown_inbound_raises():
    raw = {
        "users": {"u": _BASE_USER_VLESS},
        "servers": {"node": {"xray": {
            "inbounds": {"vless_in": _vless_inbound()},
            "outbounds": {"direct_out": {"mode": "direct"}},
            "rules": [{"inbound": "missing", "outbound": "direct_out"}],
        }}},
    }
    with pytest.raises(ValueError, match="missing"):
        _build_resolved(raw)


def test_rule_unknown_outbound_raises():
    raw = {
        "users": {"u": _BASE_USER_VLESS},
        "servers": {"node": {"xray": {
            "inbounds": {"vless_in": _vless_inbound()},
            "outbounds": {"direct_out": {"mode": "direct"}},
            "rules": [{"inbound": "vless_in", "outbound": "phantom"}],
        }}},
    }
    with pytest.raises(ValueError, match="phantom"):
        _build_resolved(raw)


def test_match_users_socks_raises():
    raw = {
        "users": {"u": _BASE_USER_VLESS},
        "servers": {"node": {"xray": {
            "inbounds": {"socks_in": {**_DEFAULT_LISTEN, "protocol": "socks"}},
            "outbounds": {"direct_out": {"mode": "direct"}},
            "rules": [{"inbound": "socks_in", "match": {"users": ["u"]}, "outbound": "direct_out"}],
        }}},
    }
    with pytest.raises(ValueError, match="socks"):
        _build_resolved(raw)


def test_rule_unknown_user_in_match_raises():
    raw = {
        "users": {"u": _BASE_USER_VLESS},
        "servers": {"node": {"xray": {
            "inbounds": {"vless_in": _vless_inbound()},
            "outbounds": {"direct_out": {"mode": "direct"}},
            "rules": [{"inbound": "vless_in", "match": {"users": ["phantom"]}, "outbound": "direct_out"}],
        }}},
    }
    with pytest.raises(ValueError, match="phantom"):
        _build_resolved(raw)


# ---------- upstream-outbound dedup ----------


_SITED_REALITY = {**_BASE_REALITY, "other_dest_name": "fake"}


def test_upstream_dedup_per_user_vnext():
    """Два разных pool-outbound на тот же сервер с разными user_vnext → два upstream-outbound тега."""
    raw = {
        "users": {
            "u": _BASE_USER_VLESS,
            "relay_a": {"vless_email": "ra@x", "vless_uuid": "11111111-aaaa-1111-1111-111111111111"},
            "relay_b": {"vless_email": "rb@x", "vless_uuid": "11111111-bbbb-1111-1111-111111111111"},
        },
        "sites": {"fake": "www.example.com"},
        "pools": {"p_a": ["edge"], "p_b": ["edge"]},
        "servers": {
            "router": {
                "ip": "1.0.0.1",
                "xray": {
                    "inbounds": {"vless_in": _vless_inbound(reality=_SITED_REALITY)},
                    "outbounds": {
                        "out_a": {"mode": "pool", "user_vnext": "relay_a", "pool_vnext": "p_a"},
                        "out_b": {"mode": "pool", "user_vnext": "relay_b", "pool_vnext": "p_b"},
                    },
                    "rules": [
                        {"inbound": "vless_in", "match": {"users": ["u"]}, "outbound": "out_a"},
                        {"inbound": "vless_in", "outbound": "out_b"},
                    ],
                },
            },
            "edge": {
                "ip": "1.0.0.2",
                "xray": {"inbounds": {"vless_in": _vless_inbound(users=["relay_a", "relay_b"], reality=_SITED_REALITY)}},
            },
        },
    }
    spec, models = _build_resolved(raw)
    config = generate_xray_config(models["router"], models, spec.pools)
    upstream_tags = sorted(o["tag"] for o in config["outbounds"] if o["tag"].startswith("__upstream__"))
    assert upstream_tags == ["__upstream__edge__relay_a", "__upstream__edge__relay_b"]


def test_upstream_dedup_same_user_vnext_two_pools():
    """Два pool-outbound с одинаковым user_vnext, разные пулы с пересечением → upstream'ы только на уникальные серверы."""
    raw = {
        "users": {
            "u": _BASE_USER_VLESS,
            "relay": _RELAY_USER_VLESS,
        },
        "sites": {"fake": "www.example.com"},
        "pools": {"p1": ["edge_a", "edge_b"], "p2": ["edge_b", "edge_c"]},
        "servers": {
            "router": {
                "ip": "1.0.0.1",
                "xray": {
                    "inbounds": {"vless_in": _vless_inbound(reality=_SITED_REALITY)},
                    "outbounds": {
                        "out1": {"mode": "pool", "user_vnext": "relay", "pool_vnext": "p1"},
                        "out2": {"mode": "pool", "user_vnext": "relay", "pool_vnext": "p2"},
                    },
                    "rules": [
                        {"inbound": "vless_in", "match": {"users": ["u"]}, "outbound": "out1"},
                        {"inbound": "vless_in", "outbound": "out2"},
                    ],
                },
            },
            "edge_a": {"ip": "1.0.0.2", "xray": {"inbounds": {"vless_in": _vless_inbound(users=["relay"], reality=_SITED_REALITY)}}},
            "edge_b": {"ip": "1.0.0.3", "xray": {"inbounds": {"vless_in": _vless_inbound(users=["relay"], reality=_SITED_REALITY)}}},
            "edge_c": {"ip": "1.0.0.4", "xray": {"inbounds": {"vless_in": _vless_inbound(users=["relay"], reality=_SITED_REALITY)}}},
        },
    }
    spec, models = _build_resolved(raw)
    config = generate_xray_config(models["router"], models, spec.pools)
    upstream_tags = sorted(o["tag"] for o in config["outbounds"] if o["tag"].startswith("__upstream__"))
    assert upstream_tags == [
        "__upstream__edge_a__relay",
        "__upstream__edge_b__relay",
        "__upstream__edge_c__relay",
    ]


# ---------- CLI: command_get / select_inbound_user_pair ----------


def _make_args(*, server_name, user_name, inbound_tag=None, json=False, link=False, qr=False, config="ignored"):
    return argparse.Namespace(
        config=config,
        server_name=server_name,
        user_name=user_name,
        inbound_tag=inbound_tag,
        json=json,
        link=link,
        qr=qr,
    )


def test_select_inbound_user_pair_zero_inbounds_raises():
    raw = {
        "users": {"u": _BASE_USER_VLESS, "alice": {"vless_email": "a@x", "vless_uuid": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"}},
        "servers": {"node": {"xray": {"inbounds": {"vless_in": _vless_inbound(users=["u"])}}}},
    }
    _, models = _build_resolved(raw)
    with pytest.raises(ValueError, match="не подписан ни на один inbound"):
        select_inbound_user_pair(models["node"], "alice", None)


def test_select_inbound_user_pair_one_inbound_auto_picks():
    raw = {
        "users": {"u": _BASE_USER_VLESS},
        "servers": {"node": {"xray": {"inbounds": {"only_in": _vless_inbound(users=["u"])}}}},
    }
    _, models = _build_resolved(raw)
    inbound, user = select_inbound_user_pair(models["node"], "u", None)
    assert inbound.tag == "only_in"
    assert user.name == "u"


def test_select_inbound_user_pair_two_inbounds_requires_i_flag():
    raw = {
        "users": {"u": {**_BASE_USER_VLESS, "wg_ip": "10.0.0.2"}},
        "servers": {"node": {"xray": {"inbounds": {
            "vless_in": _vless_inbound(users=["u"]),
            "wg_in": _wg_inbound(users=["u"]),
        }}}},
    }
    _, models = _build_resolved(raw)
    with pytest.raises(ValueError, match=r"-i/--inbound"):
        select_inbound_user_pair(models["node"], "u", None)


def test_select_inbound_user_pair_with_i_flag_validates_user_in_inbound():
    raw = {
        "users": {
            "alice": {"vless_email": "a@x", "vless_uuid": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"},
            "bob":   {"vless_email": "b@x", "vless_uuid": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"},
        },
        "servers": {"node": {"xray": {"inbounds": {
            "in_alice": _vless_inbound(users=["alice"]),
            "in_bob":   _vless_inbound(users=["bob"]),
        }}}},
    }
    _, models = _build_resolved(raw)
    # alice указывает -i in_bob → ошибка (alice не подписана на in_bob).
    with pytest.raises(ValueError, match="alice"):
        select_inbound_user_pair(models["node"], "alice", "in_bob")
    # bob указывает -i in_bob → OK.
    inbound, user = select_inbound_user_pair(models["node"], "bob", "in_bob")
    assert inbound.tag == "in_bob"
    assert user.name == "bob"


def test_select_inbound_user_pair_unknown_inbound_tag_raises():
    raw = {
        "users": {"u": _BASE_USER_VLESS},
        "servers": {"node": {"xray": {"inbounds": {"vless_in": _vless_inbound(users=["u"])}}}},
    }
    _, models = _build_resolved(raw)
    with pytest.raises(ValueError, match="нет inbound с тегом"):
        select_inbound_user_pair(models["node"], "u", "phantom")
