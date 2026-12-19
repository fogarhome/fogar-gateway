"""Integration: pipeline_event messages appear in WS stream when status in output_mode."""

from tests.integration.conftest import VALID_KEY

HANDSHAKE_WITH_STATUS = {
    "token": VALID_KEY,
    "protocol": 5,
    "input_mode": "text",
    "output_mode": ["text", "status"],
}
HANDSHAKE_TEXT_ONLY = {
    "token": VALID_KEY,
    "protocol": 5,
    "input_mode": "text",
    "output_mode": ["text"],
}


def _collect_until_token(ws, max_messages=15):
    """Collect messages until a 'token' type appears, return all collected."""
    messages = []
    for _ in range(max_messages):
        try:
            msg = ws.receive_json()
            messages.append(msg)
            if msg.get("type") == "token":
                break
        except Exception:
            break
    return messages


def test_pipeline_events_forwarded_when_status_in_output_mode(client):
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json(HANDSHAKE_WITH_STATUS)
        ws.send_json({"type": "send", "text": "hola"})
        messages = _collect_until_token(ws)

    types = [m["type"] for m in messages]
    assert "pipeline_event" in types
    assert "token" in types


def test_pipeline_event_has_required_fields(client):
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json(HANDSHAKE_WITH_STATUS)
        ws.send_json({"type": "send", "text": "hola"})
        messages = _collect_until_token(ws)

    pipeline_events = [m for m in messages if m.get("type") == "pipeline_event"]
    assert len(pipeline_events) > 0
    for event in pipeline_events:
        assert "stage" in event
        assert "elapsed_ms" in event
        assert "turn" in event


def test_pipeline_events_not_forwarded_without_status(client):
    """Existing text-only clients must not receive pipeline_event messages."""
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json(HANDSHAKE_TEXT_ONLY)
        ws.receive_json()  # ready
        ws.send_json({"type": "send", "text": "hola"})
        assert ws.receive_json()["type"] == "message"  # 5.0 PR 2b: its echo
        turn_start = ws.receive_json()  # turn_start
        assert turn_start["type"] == "turn_start"
        msg = ws.receive_json()  # token
    assert msg["type"] == "token"


def test_session_start_event_is_first(client):
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json(HANDSHAKE_WITH_STATUS)
        ws.send_json({"type": "send", "text": "hola"})
        messages = _collect_until_token(ws)

    pipeline_events = [m for m in messages if m.get("type") == "pipeline_event"]
    assert pipeline_events[0]["stage"] == "session_start"


def test_llm_start_and_first_token_events_present(client):
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json(HANDSHAKE_WITH_STATUS)
        ws.send_json({"type": "send", "text": "hola"})
        messages = _collect_until_token(ws)

    stages = [m["stage"] for m in messages if m.get("type") == "pipeline_event"]
    assert "llm_start" in stages
    assert "llm_first_token" in stages


def test_session_registered_in_registry_after_connect(client):
    """After a WS session, the session should appear in app.state.session_registry."""
    from fogar_gateway.main import app

    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json(HANDSHAKE_WITH_STATUS)
        ws.send_json({"type": "send", "text": "hola"})
        _collect_until_token(ws)

    sessions = app.state.session_registry.get_all()
    assert len(sessions) == 1


def test_two_handshakes_in_the_same_millisecond_get_distinct_session_ids(client, monkeypatch):
    """#336: the same session_id would make the registry replace the live record and the old
    tracker's close() mark the new session as completed."""
    from types import SimpleNamespace

    from fogar_gateway.api import routes
    from fogar_gateway.main import app

    # Only the module that builds the session_id sees the frozen clock.
    monkeypatch.setattr(routes, "time", SimpleNamespace(time=lambda: 1_700_000_000.0))
    with client.websocket_connect("/ws/stream") as ws1, client.websocket_connect("/ws/stream") as ws2:
        for ws in (ws1, ws2):
            ws.send_json(HANDSHAKE_WITH_STATUS)
            ws.send_json({"type": "send", "text": "hola"})
            _collect_until_token(ws)
        ids = [s.session_id for s in app.state.session_registry.get_all()]

    assert len(ids) == len(set(ids)) == 2
