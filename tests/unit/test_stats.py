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
    assert s.snapshot() == {
        "sessions_opened": 2,
        "sessions_closed": {"normal": 1},
        "handshake_rejected": {"bad_key": 1},
        "turns": {"normal": 1, "push": 2},
        "turn_errors": {"turn_timeout": 1},
        "home_assistant": {
            "handshake_rejected": {"bad_key": 1},
            "replaced": 1,
            "frames_ignored": {"binary": 2},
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
    s.reset()
    assert s.snapshot() == {
        "sessions_opened": 0,
        "sessions_closed": {},
        "handshake_rejected": {},
        "turns": {"normal": 0, "push": 0},
        "turn_errors": {},
        "home_assistant": {"handshake_rejected": {}, "replaced": 0, "frames_ignored": {}},
    }


def test_singleton_exists():
    assert isinstance(gateway_stats, GatewayStats)
