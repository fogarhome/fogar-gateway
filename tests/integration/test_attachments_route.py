"""`POST /conversations/{id}/messages` with files and `GET …/messages/{mid}/attachments/{n}`."""

import asyncio
import base64
import json
import logging
import threading
import time
from contextlib import AsyncExitStack
from unittest.mock import AsyncMock

import pytest
from starlette.exceptions import HTTPException
from starlette.requests import Request

from fogar_gateway.api import conversation_routes as routes
from fogar_gateway.core.slots import Slots
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from fogar_gateway.services.orchestration import OrchestratorError
from tests.integration.conftest import ADMIN_TOKEN, CLIENT_ID
from tests.integration.test_events_route import BEARER, _conversation, _read, _reply, short_streams  # noqa: F401
from tests.unit.test_attachments import png

IMAGE = png(30, 20, 5000)
SECRET = "SECRETO-privado"


def _files(*files):
    return [{"name": n, "mime": m, "data": base64.b64encode(d).decode()} for n, m, d in files]


def _post(client, conv, **body):
    return client.post(f"/conversations/{conv['id']}/messages", json=body, headers=BEARER)


def _history(mock_orchestrator, media, **extra):
    row = {"role": "user", "content": "", "timestamp": 1, "idempotencyKey": "run-9:user",
           "__openclaw": {"id": "m1", "media": media}}
    empty = {"role": "user", "content": "", "timestamp": 1, "__openclaw": {"id": "m0"}}
    mock_orchestrator.request = AsyncMock(return_value={"messages": [empty, row], "hasMore": False, **extra})


def test_a_message_with_only_a_file_reaches_openclaw_and_events_carry_no_bytes(
    client, mock_orchestrator, caplog
):
    conv = _conversation(client)
    _reply(mock_orchestrator, "vista")
    caplog.set_level(logging.DEBUG, logger="fogar_gateway")
    with client.stream("GET", "/events", headers=BEARER) as stream:
        lines = stream.iter_lines()
        _read(lines, until=lambda e: e["type"] == "ready")
        r = _post(client, conv, attachments=_files((f"{SECRET}.png", "text/plain", IMAGE)))
        assert r.status_code == 202, r.text
        got = _read(lines, until=lambda e: e["type"] == "turn_end")
    message = next(e for _, e in got if e["type"] == "message")
    assert message["text"] == "" and message["attachments"] == [
        {"index": 0, "name": f"{SECRET}.png", "mime": "image/png", "size": 5000, "width": 30, "height": 20}]
    (sent,) = mock_orchestrator.send.await_args.kwargs["attachments"]
    assert mock_orchestrator.send.await_args.args[0] == "" and base64.b64decode(sent.content) == IMAGE
    assert SECRET not in caplog.text and sent.content[:40] not in caplog.text


def test_a_text_message_is_sent_as_before(client, mock_orchestrator):
    conv = _conversation(client)
    _reply(mock_orchestrator, "ok")
    assert _post(client, conv, text="hola").status_code == 202
    assert mock_orchestrator.send.await_args.kwargs == {"attachments": []}
    for body in ({}, {"text": ""}, {"text": " ", "attachments": []}):
        r = _post(client, conv, **body)
        assert (r.status_code, r.json()) == (422, {"detail": "empty_message"})


def test_refusals_are_stable_and_never_repeat_the_file(client, mock_orchestrator):
    conv = _conversation(client)
    r = _post(client, conv, attachments=_files((f"{SECRET}.heic", "image/heic", b"\0heic")))
    assert (r.status_code, r.json()) == (422, {"detail": {"code": "unsupported_attachment", "index": 0}})
    r = _post(client, conv, attachments=_files((f"{SECRET}.png", "image/png", png(2000, 10))))
    assert (r.status_code, r.json()["detail"]) == (
        413, {"code": "attachment_too_large", "limit": "image_side", "max": 1200, "index": 0})
    for bad in ({"attachments": [{"name": SECRET, "mime": "a/b"}]}, {"text": 5, "attachments": SECRET},
                {"attachments": [{"name": SECRET, "mime": "a/b", "data": SECRET, "url": SECRET}]}):
        r = _post(client, conv, **bad)
        assert r.status_code == 422 and r.json()["detail"][0]["loc"][0] == "body" and SECRET not in r.text
    r = client.post(f"/conversations/{conv['id']}/messages", content=f'{{"text": "{SECRET}', headers=BEARER)
    assert r.status_code == 422 and SECRET not in r.text
    r = _post(client, conv, text="x" * (1024 * 1024 + 1))
    assert (r.status_code, r.json()) == (413, {"detail": "request body too large"})
    r = client.post(f"/conversations/{conv['id']}/messages", headers=BEARER,
                    content=(b" " * 1024 * 1024 for _ in range(10)))  # no Content-Length
    assert (r.status_code, r.json()) == (413, {"detail": "request body too large"})
    mock_orchestrator.send.assert_not_awaited()


def test_nobody_is_told_about_the_body_before_who_they_are(client):
    conv = _conversation(client)
    for headers, status in (({}, 401), ({"authorization": "Bearer nope"}, 401)):
        r = client.post(f"/conversations/{conv['id']}/messages", content=b"{", headers=headers)
        assert r.status_code == status
    assert client.post("/conversations/nope/messages", content=b"{", headers=BEARER).status_code == 404


def test_a_frame_openclaw_would_not_take_is_413(client, mock_orchestrator):
    conv = _conversation(client)
    mock_orchestrator.send.side_effect = OrchestratorError("message_too_large")
    r = _post(client, conv, text="x")
    assert (r.status_code, r.json()) == (413, {"detail": "message_too_large"})


def test_history_and_download(client, mock_orchestrator):
    conv = _conversation(client)
    _history(mock_orchestrator, [{
        "url": "media://inbound/a---1.png", "contentType": "image/png", "fileName": "a\u202e ñ\".png",
        "sizeBytes": 5000, "width": 30, "height": 20}])
    r = client.get(f"/conversations/{conv['id']}/messages", headers=BEARER)
    (message,) = r.json()["messages"]  # the row with neither text nor files stays out
    assert (message["id"], message["text"]) == ("m1", "") and message["attachments"] == [
        {"index": 0, "name": "a ñ_.png", "mime": "image/png", "size": 5000, "width": 30, "height": 20}]
    assert "media://" not in r.text
    opened = client.get(f"/conversations/{conv['id']}?messages=5", headers=BEARER).json()
    assert opened["messages"] == [message]

    mock_orchestrator.media = AsyncMock(return_value=IMAGE)
    for mid in ("m1", "run-9"):
        r = client.get(f"/conversations/{conv['id']}/messages/{mid}/attachments/0", headers=BEARER)
        assert r.status_code == 200 and r.content == IMAGE
        assert mock_orchestrator.media.await_args.args[0] == "media://inbound/a---1.png"
        assert mock_orchestrator.media.await_args.args[2] == "m1"
    assert {k: r.headers[k] for k in (
        "content-type", "content-disposition", "x-content-type-options", "cache-control", "content-length")} == {
        "content-type": "image/png", "content-disposition": "inline; filename*=UTF-8''a%20%C3%B1_.png",
        "x-content-type-options": "nosniff", "cache-control": "private", "content-length": "5000"}
    mock_orchestrator.media.return_value = None
    for path in ("m1/attachments/0", "m1/attachments/1", "m0/attachments/0", "otro/attachments/0"):
        r = client.get(f"/conversations/{conv['id']}/messages/{path}", headers=BEARER)
        assert (r.status_code, r.json()) == (404, {"detail": "attachment_not_found"})


@pytest.mark.parametrize("mime", ["image/svg+xml", "text/html", "application/pdf"])
def test_only_our_images_open_inside_the_page(client, mock_orchestrator, mime):
    conv = _conversation(client)
    _history(mock_orchestrator, [{"url": "media://inbound/x", "contentType": mime, "fileName": "x"}])
    mock_orchestrator.media = AsyncMock(return_value=b"<svg onload=alert(1)>")
    r = client.get(f"/conversations/{conv['id']}/messages/m1/attachments/0", headers=BEARER)
    assert r.headers["content-disposition"].startswith("attachment;")
    assert r.headers["content-type"] == ("application/pdf" if mime == "application/pdf" else "application/octet-stream")


@pytest.mark.parametrize("code, status", [("orchestrator_unavailable", 503), ("orchestrator_error", 502)])
def test_download_with_openclaw_down(client, mock_orchestrator, code, status):
    conv = _conversation(client)
    _history(mock_orchestrator, [{"url": "media://inbound/x", "contentType": "image/png"}])
    mock_orchestrator.media = AsyncMock(side_effect=OrchestratorRequestError(code))
    r = client.get(f"/conversations/{conv['id']}/messages/m1/attachments/0", headers=BEARER)
    assert (r.status_code, r.json()) == (status, {"detail": code})


def test_a_waiting_message_keeps_its_files_in_the_snapshot(client, mock_orchestrator):
    conv = _conversation(client)
    from fogar_gateway.services.channel import ChannelMessage

    channel = client.app.state.channel_hub.get_or_create(
        client.portal.call(client.app.state.conversations.get, conv["id"]))
    meta = {"index": 0, "name": "a.png", "mime": "image/png", "size": 1}
    channel.pending_messages = lambda: [
        ChannelMessage("r1", conv["id"], "", "tv", "TV", "pending", (meta,))]
    r = client.get(f"/conversations/{conv['id']}", headers=BEARER)
    assert r.json()["pending"][0]["attachments"] == [meta]
    assert json.loads(r.text)["pending"][0]["text"] == ""


@pytest.mark.parametrize("raw", [
    b'{"attachments":[' + b"0," * 300_000 + b"0]}",
    b'{"text":"a","attachments":[' + b"{}," * 300_000 + b"{}]}",
    b"{" + b",".join(b'"k%d":0' % i for i in range(300_000)) + b"}",
])
def test_a_body_of_countless_parts_is_a_short_422(client, mock_orchestrator, raw):
    conv = _conversation(client)
    start = time.perf_counter()
    r = client.post(f"/conversations/{conv['id']}/messages", content=raw, headers=BEARER)
    assert r.status_code == 422 and len(r.content) < 500 and time.perf_counter() - start < 1
    mock_orchestrator.send.assert_not_awaited()


def test_text_with_many_commas_and_a_bom_still_goes_out(client, mock_orchestrator):
    conv = _conversation(client)
    _reply(mock_orchestrator, "ok")
    text = '\\",' * 5000 + "\ud800"  # and half a surrogate pair, which the channel drops
    raw = b"\xef\xbb\xbf" + json.dumps({"text": text}).encode()
    r = client.post(f"/conversations/{conv['id']}/messages", content=raw, headers=BEARER)
    assert r.status_code == 202, r.text
    assert mock_orchestrator.send.await_args.args[0].rstrip("\ud800") == text[:-1]


@pytest.mark.parametrize("raw", [b"[" * 100_000, b'{"text": ' + b"1" * 5000 + b"}", b"\xff\xfe\xff", b"", b"[]"])
def test_a_body_that_is_not_json_is_422(client, raw):
    conv = _conversation(client)
    r = client.post(f"/conversations/{conv['id']}/messages", content=raw, headers=BEARER)
    assert r.status_code == 422 and r.json()["detail"][0]["loc"][0] == "body"


def test_a_device_retired_while_it_uploads_does_not_send(client, mock_orchestrator, monkeypatch):
    conv = _conversation(client)
    read = Request.stream

    async def slow(request):
        async for chunk in read(request):
            yield chunk
        if request.method == "POST":
            r = await asyncio.to_thread(
                client.delete, f"/home/devices/{CLIENT_ID}", headers={"x-admin-token": ADMIN_TOKEN})
            assert r.status_code == 204

    monkeypatch.setattr(Request, "stream", slow)
    assert _post(client, conv, text="hola").status_code == 401
    mock_orchestrator.send.assert_not_awaited()


async def test_the_body_has_a_deadline(monkeypatch):
    monkeypatch.setattr(routes, "BODY_TIMEOUT_S", 0.05)

    async def receive():
        await asyncio.sleep(5)

    request = Request({"type": "http", "method": "POST", "headers": []}, receive)
    async with AsyncExitStack() as held:
        with pytest.raises(HTTPException) as e:
            await routes._read_body(request, "ana", held)
    assert (e.value.status_code, e.value.detail) == (408, "body_timeout")


def test_uploads_have_few_slots_and_a_small_message_needs_none(client, mock_orchestrator, monkeypatch):
    slots = Slots(total=1, each=1, wait_s=0.05)
    monkeypatch.setattr(routes, "_uploads", slots)
    conv = _conversation(client)
    _reply(mock_orchestrator, "ok")
    pdf = _files(("a.pdf", "", b"%PDF-" + bytes(2 * 1024 * 1024)))
    hold = slots.hold("otra persona")
    client.portal.call(hold.__aenter__)
    r = _post(client, conv, attachments=pdf)
    assert (r.status_code, r.json(), r.headers["retry-after"]) == (503, {"detail": "transfers_busy"}, "5")
    assert _post(client, conv, text="hola", attachments=_files(("a.png", "", IMAGE))).status_code == 202
    client.portal.call(hold.__aexit__, None, None, None)
    for _ in range(2):  # given back after a refusal and after a send
        assert _post(client, conv, attachments=pdf).status_code == 202


async def test_one_person_never_takes_every_slot():
    slots = Slots(total=3, each=2, wait_s=0.02)
    async with slots.hold("ana"), slots.hold("ana"):
        with pytest.raises(HTTPException) as e:
            async with slots.hold("ana"):
                pass
        assert (e.value.status_code, e.value.detail) == (429, "too_many_transfers")
        async with slots.hold("bea"):
            with pytest.raises(HTTPException) as e:
                async with slots.hold("leo"):
                    pass
            assert e.value.status_code == 503
    async with slots.hold("ana"), slots.hold("ana"), slots.hold("leo"):
        pass


def test_a_download_keeps_its_slot_until_it_is_sent(client, mock_orchestrator, monkeypatch):
    slots = Slots(total=1, each=1, wait_s=0.05)
    monkeypatch.setattr(routes, "_downloads", slots)
    conv = _conversation(client)
    _history(mock_orchestrator, [{"url": "media://inbound/x", "contentType": "image/png"}])
    sent, reading = threading.Event(), threading.Event()

    async def media(*_):
        reading.set()
        await asyncio.to_thread(sent.wait, 5)
        return IMAGE

    mock_orchestrator.media = media
    path = f"/conversations/{conv['id']}/messages/m1/attachments/0"
    first = []
    thread = threading.Thread(target=lambda: first.append(client.get(path, headers=BEARER)))
    thread.start()
    assert reading.wait(5)
    assert client.get(path, headers=BEARER).status_code == 429
    sent.set()
    thread.join(5)
    assert first[0].content == IMAGE and client.get(path, headers=BEARER).status_code == 200


@pytest.mark.parametrize(("gone", "status"), [(False, 409), (True, 404)])
def test_a_chat_deleted_while_it_uploads_does_not_send(client, mock_orchestrator, monkeypatch, gone, status):
    conv = _conversation(client)
    read, service = Request.stream, client.app.state.conversations

    async def slow(request):
        async for chunk in read(request):
            yield chunk
        conversation = await service.get(conv["id"])
        service.index.seal(conversation.session_key)
        if gone:
            await service.delete(conversation)

    monkeypatch.setattr(Request, "stream", slow)
    assert _post(client, conv, attachments=_files(("a.png", "image/png", IMAGE))).status_code == status
    mock_orchestrator.send.assert_not_awaited()
