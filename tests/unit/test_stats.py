from fogar_gateway.services.stats import GatewayStats, gateway_stats


def test_stats_counts_and_snapshot():
    s = GatewayStats()
    s.session_opened()
    s.session_opened()
    s.session_closed("normal")
    s.handshake_rejected("bad_key")
    s.turn_started("normal")
    s.turn_started("push")
    s.turn_started("push")
    s.turn_error("turn_timeout")
    s.ha_handshake_rejected("bad_key")
    s.ha_replaced()
    s.ha_frame_ignored("binary")
    s.ha_frame_ignored("binary")
    s.announcement("ok")
    s.announcement("device_offline")
    s.announcement("ok")
    s.tool_call("ok")
    s.tool_call("timeout")
    s.tool_call("timeout")
    assert s.snapshot() == {
        "audit": {"failed": 0, "dropped_deny": 0},
        "authz": {"policy_errors": {}},
        "sessions_opened": 2,
        "sessions_closed": {"normal": 1},
        "handshake_rejected": {"bad_key": 1},
        "turns": {"normal": 1, "push": 2},
        "turn_errors": {"turn_timeout": 1},
        "announcements": {"ok": 2, "device_offline": 1},
        "tools": {"calls": {"ok": 1, "timeout": 2}},
        "home_assistant": {
            "handshake_rejected": {"bad_key": 1},
            "replaced": 1,
            "frames_ignored": {"binary": 2},
            "tunnels": {"opened": 0, "closed": 0},
            "syncs": {"ok": 0, "failed": 0},
            "request_timeouts": 0,
            "parts": 0,
            "dropped": {},
            "actions": {},
            "policy_errors": 0,
        },
    }
    assert type(s.snapshot()["turns"]) is dict


def test_reset_zeroes():
    s = GatewayStats()
    s.session_opened()
    s.session_closed("x")
    s.handshake_rejected("y")
    s.turn_started("normal")
    s.turn_error("z")
    s.ha_handshake_rejected("w")
    s.ha_replaced()
    s.ha_frame_ignored("invalid")
    s.announcement("ok")
    s.tool_call("ok")
    s.reset()
    assert s.snapshot() == {
        "audit": {"failed": 0, "dropped_deny": 0},
        "authz": {"policy_errors": {}},
        "sessions_opened": 0,
        "sessions_closed": {},
        "handshake_rejected": {},
        "turns": {"normal": 0, "push": 0},
        "turn_errors": {},
        "announcements": {},
        "tools": {"calls": {}},
        "home_assistant": {
            "handshake_rejected": {},
            "replaced": 0,
            "frames_ignored": {},
            "tunnels": {"opened": 0, "closed": 0},
            "syncs": {"ok": 0, "failed": 0},
            "request_timeouts": 0,
            "parts": 0,
            "dropped": {},
            "actions": {},
            "policy_errors": 0,
        },
    }


def test_ha_tunnel_counters_increment():
    s = GatewayStats()
    s.ha_tunnel("opened")
    s.ha_tunnel("opened")
    s.ha_tunnel("closed")
    s.ha_sync("ok")
    s.ha_sync("failed")
    s.ha_sync("failed")
    s.ha_request_timeout()
    s.ha_part()
    s.ha_part()
    s.ha_part()
    s.ha_dropped("too_large")
    s.ha_dropped("unknown_id")
    s.ha_dropped("unknown_id")
    ha = s.snapshot()["home_assistant"]
    assert ha["tunnels"] == {"opened": 2, "closed": 1}
    assert ha["syncs"] == {"ok": 1, "failed": 2}
    assert ha["request_timeouts"] == 1
    assert ha["parts"] == 3
    assert ha["dropped"] == {"too_large": 1, "unknown_id": 2}
    s.reset()
    assert s.snapshot()["home_assistant"]["tunnels"] == {"opened": 0, "closed": 0}


def test_ha_action_counters():
    s = GatewayStats()
    s.ha_action("ok")
    s.ha_action("ok")
    s.ha_action("denied")
    s.ha_action("confirmation_required")
    s.ha_policy_error()
    ha = s.snapshot()["home_assistant"]
    assert ha["actions"] == {"ok": 2, "denied": 1, "confirmation_required": 1}
    assert ha["policy_errors"] == 1
    s.reset()
    ha = s.snapshot()["home_assistant"]
    assert ha["actions"] == {}
    assert ha["policy_errors"] == 0


def test_audit_and_authz_counters_are_in_the_snapshot():
    from fogar_gateway.services import audit
    from fogar_gateway.services.authz import policy_errors

    audit.counters["failed"] += 2
    audit.counters["dropped_deny"] += 5
    policy_errors["RuntimeError"] += 1
    try:
        snap = GatewayStats().snapshot()
        assert snap["audit"] == {"failed": 2, "dropped_deny": 5}
        assert snap["authz"] == {"policy_errors": {"RuntimeError": 1}}
    finally:
        policy_errors.clear()  # de proceso: que no se filtre a otros tests


def test_singleton_exists():
    assert isinstance(gateway_stats, GatewayStats)
