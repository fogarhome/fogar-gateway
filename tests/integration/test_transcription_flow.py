"""
A partial transcription that arrives mid-response never interrupts it (5.0, #406: the
barge-in left the gateway; it was #108's `barge_in_enabled=False` case, now the only one).
"""

import asyncio
import json
import threading

import pytest
import websockets
from sqlmodel import Session
from starlette.testclient import TestClient

from fogar_gateway.core.config import settings
from fogar_gateway.db.models import ClientRecord
from fogar_gateway.main import app
from fogar_gateway.services.auth import hash_key
from tests.fakes.orchestrator import OrchestratorEvent, wire_stream_orchestrator
from tests.integration.conftest import (
    CLIENT_ID,
    CLIENT_NAME,
    VALID_KEY,
    make_mock_orchestrator,
    make_mock_registry,
)

HANDSHAKE_AUDIO = {
    "token": VALID_KEY,
    "protocol": 5,
    "input_mode": "audio",
    "output_mode": ["text"],
}

# ---------------------------------------------------------------------------
# Fake transcriber WS server: sends a final transcription on the first audio
# chunk, then a long partial on the second chunk (protocol 2 frames).
# ---------------------------------------------------------------------------

_FAKE_TRANSCRIBER_PORT = 0  # puerto libre que asigna el SO al arrancar (#266)
_fake_transcriber_started = False


def _start_fake_transcriber():
    global _fake_transcriber_started
    if _fake_transcriber_started:
        return
    _fake_transcriber_started = True

    async def handler(ws):
        raw = await ws.recv()
        msg = json.loads(raw)
        assert msg["type"] == "start"
        assert msg["protocol"] == 2
        await ws.send(
            json.dumps(
                {
                    "type": "ready",
                    "protocol": 2,
                    "session_id": "test-transcription-session",
                }
            )
        )
        chunk_count = 0
        async for chunk in ws:
            if isinstance(chunk, bytes) and len(chunk) > 0:
                chunk_count += 1
                if chunk_count == 1:
                    await ws.send(
                        json.dumps(
                            {
                                "type": "final",
                                "utterance": 1,
                                "text": "hola audio",
                                "complete": True,
                            }
                        )
                    )
                elif chunk_count == 2:
                    await ws.send(
                        json.dumps(
                            {
                                "type": "partial",
                                "utterance": 2,
                                "text": "esto es una interrupcion larga",
                            }
                        )
                    )

    loop = asyncio.new_event_loop()

    bound = threading.Event()

    async def run():
        global _FAKE_TRANSCRIBER_PORT
        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            _FAKE_TRANSCRIBER_PORT = server.sockets[0].getsockname()[1]
            bound.set()
            await asyncio.Future()

    thread = threading.Thread(
        target=lambda: loop.run_until_complete(run()),
        daemon=True,
    )
    thread.start()
    assert bound.wait(5), "fake transcriber did not start"


@pytest.fixture(scope="module", autouse=True)
def start_fake_transcriber():
    _start_fake_transcriber()
    old_url = settings.TRANSCRIBER_WS_URL
    settings.TRANSCRIBER_WS_URL = f"127.0.0.1:{_FAKE_TRANSCRIBER_PORT}"
    yield
    settings.TRANSCRIBER_WS_URL = old_url


# ---------------------------------------------------------------------------
# Test
# ---------------------------------------------------------------------------


def test_partial_does_not_interrupt_in_flight_response(mock_services, db_engine, monkeypatch):
    """A slow (long) agent response + a partial transcription mid-response → the response
    keeps streaming to completion and ends `done`, one turn_start and one turn_end."""
    with Session(db_engine) as s:
        s.add(
            ClientRecord(
                id=CLIENT_ID,
                name=CLIENT_NAME,
                key_hash=hash_key(VALID_KEY),
                is_active=True,
            )
        )
        s.commit()

    mock_orch = make_mock_orchestrator()

    async def _stream(text, session_key=None):
        yield OrchestratorEvent(type="token", content="respuesta ")
        await asyncio.sleep(0.3)  # keeps the turn active while the partial arrives
        yield OrchestratorEvent(type="token", content="larga completa")
        yield OrchestratorEvent(type="status", content="done")

    mock_orch.stream_response = _stream
    mock_reg = make_mock_registry(mock_orch)

    from unittest.mock import AsyncMock as _AM
    from unittest.mock import MagicMock

    monkeypatch.setattr("fogar_gateway.main.ReconnectingOpenClawClient", lambda *a, **kw: mock_reg)
    monkeypatch.setattr("fogar_gateway.main.OpenClawClient", lambda *a, **kw: MagicMock())
    monkeypatch.setattr("fogar_gateway.main.FrameDispatcher", lambda *a, **kw: MagicMock())
    mock_reg.connect = _AM()
    mock_reg.close = _AM()

    received_types = []

    with TestClient(app) as client, client.websocket_connect("/ws/stream") as ws:
        wire_stream_orchestrator(mock_reg, app.state.channel_hub)  # 5.0 PR 2b
        ws.send_json(HANDSHAKE_AUDIO)
        ws.send_bytes(b"\x00" * 512)  # chunk 1 -> final transcription

        msg = None
        for _ in range(10):
            msg = ws.receive_json()
            if msg.get("type") == "transcription":
                break
        assert msg["type"] == "transcription"
        assert msg["text"] == "hola audio"

        ws.send_json({"type": "send", "text": msg["text"]})  # starts the turn

        assert ws.receive_json()["type"] == "message"  # 5.0 PR 2b: its echo
        msg = ws.receive_json()  # turn_start
        assert msg["type"] == "turn_start"

        msg = ws.receive_json()  # first token
        assert msg["type"] == "token"
        assert msg["text"] == "respuesta "

        ws.send_bytes(b"\x00" * 512)  # chunk 2 -> partial while turn is active

        # The turn completes with a {"type": "turn_end"} wire frame (see
        # bridge.py's pipe_tokens()) — the mock orchestrator's internal
        # OrchestratorEvent(type="status", content="done") is consumed by
        # call_orchestrator() and never reaches the client verbatim.
        for _ in range(10):
            msg = ws.receive_json()
            received_types.append(msg.get("type"))
            if msg.get("type") == "turn_end":
                break

    assert msg == {"type": "turn_end", "turn_id": "t-1", "reason": "done"}
    assert received_types.count("turn_end") == 1
    assert "turn_start" not in received_types  # one pair on this socket
    assert "transcription_partial" in received_types
    assert "token" in received_types  # second token still delivered, response not cut off
