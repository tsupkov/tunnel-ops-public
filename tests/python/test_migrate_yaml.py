"""Round-trip-тесты scripts/migrate_yaml.py: singular → multi → resolve."""

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import migrate_yaml  # noqa: E402

from runtime_config_builder import (  # noqa: E402
    build_merged_server_configs,
    build_resolved_server_configs,
    normalize_config_tree,
)


def _migrate_then_resolve(raw: dict):
    migrated = migrate_yaml.migrate(raw)
    spec = normalize_config_tree(migrated)
    merged = build_merged_server_configs(spec)
    return migrated, build_resolved_server_configs(spec, merged)


def test_migrate_direct_only_singular_yaml():
    raw = {
        "users": {"u": {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"}},
        "sites": {"fake": "www.example.com"},
        "servers": {"node": {
            "ip": "1.0.0.1",
            "xray": {
                "inbound": {
                    "listen_url": "0.0.0.0",
                    "listen_port": 443,
                    "protocol": "vless",
                    "vless_param": {
                        "mode": "raw-reality",
                        "users": ["u"],
                        "reality": {
                            "private_key": "PRIV",
                            "public_key": "PUB",
                            "short_id": "aabb",
                            "other_dest_name": "fake",
                            "other_dest_port": 443,
                        },
                    },
                },
                "outbound": {"mode": "direct"},
            },
        }},
    }
    migrated, models = _migrate_then_resolve(raw)
    server_xray = migrated["servers"]["node"]["xray"]
    assert "vless_in" in server_xray["inbounds"]
    assert "direct_out" in server_xray["outbounds"]
    assert server_xray["rules"] == [{"inbound": "vless_in", "outbound": "direct_out"}]
    assert "node" in models


def test_migrate_pool_singular_yaml():
    raw = {
        "users": {
            "u": {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"},
            "relay": {"vless_email": "r@x", "vless_uuid": "22222222-2222-2222-2222-222222222222"},
        },
        "sites": {"fake": "www.example.com"},
        "pools": {"p": ["edge"]},
        "servers": {
            "node": {
                "ip": "1.0.0.1",
                "xray": {
                    "inbound": {
                        "listen_url": "0.0.0.0",
                        "listen_port": 443,
                        "protocol": "vless",
                        "vless_param": {
                            "mode": "raw-reality",
                            "users": ["u"],
                            "reality": {
                                "private_key": "PRIV",
                                "public_key": "PUB",
                                "short_id": "aabb",
                                "other_dest_name": "fake",
                                "other_dest_port": 443,
                            },
                        },
                    },
                    "outbound": {"mode": "pool", "user_vnext": "relay", "pool_vnext": "p"},
                },
            },
            "edge": {
                "ip": "1.0.0.2",
                "xray": {
                    "inbound": {
                        "listen_url": "0.0.0.0",
                        "listen_port": 443,
                        "protocol": "vless",
                        "vless_param": {
                            "mode": "raw-reality",
                            "users": ["relay"],
                            "reality": {
                                "private_key": "PRIV",
                                "public_key": "PUB",
                                "short_id": "ccdd",
                                "other_dest_name": "fake",
                                "other_dest_port": 443,
                            },
                        },
                    },
                    "outbound": {"mode": "direct"},
                },
            },
        },
    }
    migrated, models = _migrate_then_resolve(raw)
    node_xray = migrated["servers"]["node"]["xray"]
    assert node_xray["outbounds"]["pool_out"] == {"mode": "pool", "user_vnext": "relay", "pool_vnext": "p"}
    assert node_xray["rules"] == [{"inbound": "vless_in", "outbound": "pool_out"}]
    assert models["node"].xray_outbounds["pool_out"].pool_vnext_servers == ["edge"]


def test_migrate_route_splits_into_per_pool_outbounds():
    raw = {
        "users": {
            "alice": {"vless_email": "a@x", "vless_uuid": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"},
            "bob":   {"vless_email": "b@x", "vless_uuid": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"},
            "relay": {"vless_email": "r@x", "vless_uuid": "22222222-2222-2222-2222-222222222222"},
        },
        "sites": {"fake": "www.example.com"},
        "pools": {"pool_eu": ["edge_eu"], "pool_us": ["edge_us"]},
        "servers": {
            "node": {
                "ip": "1.0.0.1",
                "xray": {
                    "inbound": {
                        "listen_url": "0.0.0.0",
                        "listen_port": 443,
                        "protocol": "vless",
                        "vless_param": {
                            "mode": "raw-reality",
                            "users": ["alice", "bob"],
                            "reality": {
                                "private_key": "PRIV",
                                "public_key": "PUB",
                                "short_id": "aabb",
                                "other_dest_name": "fake",
                                "other_dest_port": 443,
                            },
                        },
                    },
                    "outbound": {
                        "mode": "route",
                        "user_vnext": "relay",
                        "user_routes": {"alice": "pool_eu", "bob": "pool_us"},
                    },
                },
            },
            "edge_eu": {
                "ip": "1.0.0.2",
                "xray": {
                    "inbound": {
                        "listen_url": "0.0.0.0",
                        "listen_port": 443,
                        "protocol": "vless",
                        "vless_param": {
                            "mode": "raw-reality",
                            "users": ["relay"],
                            "reality": {
                                "private_key": "PRIV",
                                "public_key": "PUB",
                                "short_id": "aabb",
                                "other_dest_name": "fake",
                                "other_dest_port": 443,
                            },
                        },
                    },
                    "outbound": {"mode": "direct"},
                },
            },
            "edge_us": {
                "ip": "1.0.0.3",
                "xray": {
                    "inbound": {
                        "listen_url": "0.0.0.0",
                        "listen_port": 443,
                        "protocol": "vless",
                        "vless_param": {
                            "mode": "raw-reality",
                            "users": ["relay"],
                            "reality": {
                                "private_key": "PRIV",
                                "public_key": "PUB",
                                "short_id": "aabb",
                                "other_dest_name": "fake",
                                "other_dest_port": 443,
                            },
                        },
                    },
                    "outbound": {"mode": "direct"},
                },
            },
        },
    }
    migrated, models = _migrate_then_resolve(raw)
    node_xray = migrated["servers"]["node"]["xray"]
    assert set(node_xray["outbounds"]) == {"pool_eu", "pool_us"}
    assert node_xray["outbounds"]["pool_eu"]["pool_vnext"] == "pool_eu"
    assert node_xray["outbounds"]["pool_us"]["pool_vnext"] == "pool_us"
    rule_pairs = [(r.get("match", {}).get("users"), r["outbound"]) for r in node_xray["rules"]]
    assert (["alice"], "pool_eu") in rule_pairs
    assert (["bob"], "pool_us") in rule_pairs
    assert "node" in models


def test_migrate_defaults_inbound_to_inbounds_map():
    raw = {
        "defaults": {
            "xray": {
                "inbound": {
                    "listen_url": "0.0.0.0",
                    "listen_port": 443,
                    "protocol": "vless",
                    "vless_param": {
                        "mode": "raw-reality",
                        "reality": {
                            "private_key": "PRIV",
                            "public_key": "PUB",
                            "short_id": "aabb",
                            "other_dest_port": 443,
                        },
                    },
                },
                "outbound": {"mode": "direct"},
            }
        },
        "users": {"u": {"vless_email": "u@x", "vless_uuid": "11111111-1111-1111-1111-111111111111"}},
        "sites": {"fake": "www.example.com"},
        "servers": {
            "node": {
                "ip": "1.0.0.1",
                "xray": {
                    "inbound": {
                        "vless_param": {
                            "users": ["u"],
                            "reality": {"other_dest_name": "fake"},
                        }
                    }
                },
            }
        },
    }
    migrated, models = _migrate_then_resolve(raw)
    # defaults поднялись в inbounds.vless_in
    assert "vless_in" in migrated["defaults"]["xray"]["inbounds"]
    # defaults.xray.outbound удалён (он растаскан по серверам)
    assert "outbound" not in migrated["defaults"]["xray"]
    # сервер получил inbounds.vless_in (обновление полей) + direct_out из defaults
    server_xray = migrated["servers"]["node"]["xray"]
    assert "vless_in" in server_xray["inbounds"]
    assert "direct_out" in server_xray["outbounds"]
    # после resolve конфиг живой
    assert "node" in models


def test_migrate_socks_only_defaults():
    """socks-mtproxy-fake-chain пример: defaults содержит всё, server пустой."""
    raw = {
        "defaults": {
            "ip": "1.0.0.1",
            "xray": {
                "inbound": {
                    "listen_url": "127.0.0.1",
                    "listen_port": 1090,
                    "protocol": "socks",
                },
                "outbound": {"mode": "direct"},
            },
        },
        "servers": {"node": {}},
    }
    migrated, models = _migrate_then_resolve(raw)
    assert "socks_in" in migrated["defaults"]["xray"]["inbounds"]
    server_xray = migrated["servers"]["node"]["xray"]
    assert "direct_out" in server_xray["outbounds"]
    assert server_xray["rules"] == [{"inbound": "socks_in", "outbound": "direct_out"}]


def test_migrate_existing_examples_round_trip():
    """Round-trip через все existing example YAML файлы — ни одна миграция не должна падать."""
    for example_yaml in sorted((REPO_ROOT / "examples").glob("*/config.yaml")):
        raw = yaml.safe_load(example_yaml.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            continue
        migrated = migrate_yaml.migrate(raw)
        # Должен резолвиться без ошибок.
        spec = normalize_config_tree(migrated)
        merged = build_merged_server_configs(spec)
        build_resolved_server_configs(spec, merged)


def test_migrate_config_example_round_trip():
    raw = yaml.safe_load((REPO_ROOT / "config_example.yaml").read_text(encoding="utf-8")) or {}
    migrated = migrate_yaml.migrate(raw)
    spec = normalize_config_tree(migrated)
    merged = build_merged_server_configs(spec)
    build_resolved_server_configs(spec, merged)
