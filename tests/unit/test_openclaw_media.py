"""`OpenClawClient.media` against a real HTTP server, and files in `chat.send`."""

import asyncio
import json
import logging
import ssl
from types import SimpleNamespace

import pytest

from fogar_gateway.core.logging import configure_logging
from fogar_gateway.services.attachments import LIMITS, Attachment
from fogar_gateway.services.channel import ChannelHub
from fogar_gateway.services.openclaw.client import (
    MEDIA_MAX_BYTES,
    OpenClawClient,
    OrchestratorRequestError,
)
from fogar_gateway.services.openclaw.dispatcher import FrameDispatcher
from fogar_gateway.services.openclaw.registry import TurnRegistry
from fogar_gateway.services.orchestration import OrchestratorError
from tests.fakes.openclaw import SendOnlyOpenClawWS

SOURCE = "media://inbound/SECRETO---1.png"


def _client(port=1, **kw):
    turns = TurnRegistry()
    dispatcher = FrameDispatcher(turns, ChannelHub(turn_registry=turns))
    return OpenClawClient("127.0.0.1", port, "tok-shared", turns, dispatcher, **kw)


async def _get(answer: bytes):
    asked = []

    async def serve(reader, writer):
        asked.append((await reader.readuntil(b"\r\n\r\n")).decode())
        writer.write(answer)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with server:
        try:
            return await _client(server.sockets[0].getsockname()[1]).media(SOURCE, "agent:a:fogar-c", "m1"), asked
        except OrchestratorRequestError as e:
            return str(e), asked


def _answer(status, body=b"", kind="image/png", extra=""):
    return f"HTTP/1.1 {status} X\r\ncontent-type: {kind}\r\ncontent-length: {len(body)}\r\n{extra}\r\n".encode() + body


async def test_reads_the_file_with_the_token_in_a_header_and_no_name_in_the_log(caplog):
    root, httpx_logger = logging.getLogger(), logging.getLogger("httpx")
    before = root.handlers[:], root.level, httpx_logger.level
    try:
        configure_logging("text")
        root.addHandler(caplog.handler)
        got, (asked,) = await _get(_answer(200, b"\1\2"))
    finally:
        root.handlers[:], root.level = before[0], before[1]
        httpx_logger.setLevel(before[2])
    assert got == b"\1\2"
    first, headers = asked.split("\r\n", 1)
    assert first == ("GET /__openclaw__/assistant-media?source=media%3A%2F%2Finbound%2FSECRETO---1.png"
                     "&sessionKey=agent%3Aa%3Afogar-c&messageId=m1 HTTP/1.1")
    assert "authorization: bearer tok-shared" in headers.lower()
    assert "SECRETO" not in caplog.text


@pytest.mark.parametrize("answer, got", [
    (_answer(404), None), (_answer(410), None),
    (_answer(401), "orchestrator_error"), (_answer(500), "orchestrator_error"),
    (_answer(302, extra="location: http://127.0.0.1:1/\r\n"), "orchestrator_error"),
    (_answer(200, b"<html>", "text/html; charset=utf-8"), "orchestrator_error"),
    (b"", "orchestrator_unavailable"),
])
async def test_answers(answer, got):
    result, asked = await _get(answer)
    assert result == got and len(asked) == 1


async def test_certificates_are_loaded_once_and_only_with_tls(monkeypatch):
    made = []
    real = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context", lambda *a, **k: made.append(1) or real(*a, **k))
    for tls in (False, True):
        made.clear()
        client = _client(tls=tls)
        for _ in range(2):
            with pytest.raises(OrchestratorRequestError):
                await client.media(SOURCE, "k", "m")
        assert len(made) == int(tls)


async def test_a_file_over_the_cap_is_an_error():
    body = bytes(MEDIA_MAX_BYTES + 1)
    assert (await _get(_answer(200, body)))[0] == "orchestrator_error"
    assert LIMITS["total_bytes"] == MEDIA_MAX_BYTES


async def test_openclaw_down_and_the_scheme_of_the_socket():
    with pytest.raises(OrchestratorRequestError, match="orchestrator_unavailable"):
        await _client(1).media(SOURCE, "k", "m")
    assert _client(tls=True)._uri.replace("ws", "http", 1) == "https://127.0.0.1:1"


async def test_the_frame_carries_the_files_and_one_openclaw_would_not_take_stays_here(caplog):
    client = _client()

    def ack(frame):
        client._send_futures[frame["id"]].set_result({"ok": True, "payload": {"runId": "r1"}})

    ws = client._ws = SendOnlyOpenClawWS(ack)
    file = Attachment({"index": 0, "name": "SECRETO.pdf", "mime": "application/pdf", "size": 3}, "QUJD")
    assert await client.send("", "agent:a:c", attachments=[file]) == "r1"
    (frame,) = ws.sent
    assert frame["params"]["message"] == "" and frame["params"]["attachments"] == [
        {"type": "file", "mimeType": "application/pdf", "fileName": "SECRETO.pdf", "content": "QUJD"}]
    client.gateway_info = SimpleNamespace(max_payload=len(json.dumps(frame)))
    assert await client.send("", "agent:a:c", attachments=[file]) == "r1"  # exactly the limit
    client.gateway_info.max_payload -= 1
    with pytest.raises(OrchestratorError, match="message_too_large"):
        await client.send("", "agent:a:c", attachments=[file])
    assert len(ws.sent) == 2 and "SECRETO" not in caplog.text
