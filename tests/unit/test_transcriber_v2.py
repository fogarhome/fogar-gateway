"""fogar adapter against a fake fogar-transcriber speaking protocol 2 (JGW task 2026-12-10,
criteria C1-C9, C16-C18). Real sockets on 127.0.0.1."""

import asyncio
import logging
from unittest.mock import AsyncMock, call

import pytest

from fogar_gateway.services import transcriber_reconnecting
from fogar_gateway.services.reconnection import ConnectionState
from fogar_gateway.services.speech.ports import SttCallbacks, SttParams
from fogar_gateway.services.transcriber_reconnecting import ReconnectingTranscriberClient
from tests.fakes.transcriber_v2 import FakeTranscriberV2

FRAME = b"\0" * 640  # 20 ms of float32 silence


def _session(fake, token="", endpointing_ms=None, **kw) -> ReconnectingTranscriberClient:
    cbs = SttCallbacks(
        on_transcription=AsyncMock(), on_warning=AsyncMock(),
        on_status=AsyncMock(), on_incomplete=AsyncMock(),
    )
    return ReconnectingTranscriberClient(
        url=fake.url, client_id="c1", callbacks=cbs, token=token,
        params=SttParams(language="es", vad_threshold=0.3, endpointing_ms=endpointing_ms), **kw,
    )


async def _until(cond, timeout=3.0):
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


class _Running:
    """start() + run() in the background; close() on exit."""

    def __init__(self, session):
        self.s = session
        self.cb = session._callbacks

    async def __aenter__(self):
        await self.s.start()
        self.task = asyncio.create_task(self.s.run())
        return self

    async def __aexit__(self, *_exc):
        await self.s.close()
        await asyncio.wait([self.task], timeout=2.0)

    def transcriptions(self):
        return [c.args for c in self.cb.on_transcription.await_args_list]


@pytest.mark.parametrize(("token", "endpointing_ms"), [("", None), ("t0k", 1000)])
async def test_start_frame_is_protocol_2(token, endpointing_ms):
    """C1 / C17: start with protocol 2, language and partials; token and endpointing only
    when set; never vad_thold."""
    async with FakeTranscriberV2() as fake:
        async with _Running(_session(fake, token=token, endpointing_ms=endpointing_ms)) as r:
            conn = await fake.next_conn()
            assert r.s.state == ConnectionState.CONNECTED
    expected = {"type": "start", "protocol": 2, "language": "es", "partials": True}
    if token:
        expected["token"] = token
    if endpointing_ms:
        expected["endpointing"] = {"silence_ms": endpointing_ms}
    assert conn.start == expected


async def test_partials_off_goes_in_the_start_frame_also_after_a_reconnect():
    """TRANSCRIBER_PARTIALS=false: `partials: false` in the start frame, on every connection."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake, partials=False)) as r:
        conn = await fake.next_conn()
        assert conn.start["partials"] is False
        assert r.s.partials is False
        await conn.close(1011)
        conn2 = await fake.next_conn()
    assert conn2.start == conn.start


def test_the_fogar_provider_opens_sessions_with_the_setting():
    from types import SimpleNamespace

    from pydantic import SecretStr

    from fogar_gateway.core.config import Settings
    from fogar_gateway.services.speech.fogar import FogarSttProvider

    assert Settings.model_fields["TRANSCRIBER_PARTIALS"].default is True
    for value in (True, False):
        provider = FogarSttProvider(Settings(TRANSCRIBER_PARTIALS=value, TRANSCRIBER_TOKEN=SecretStr("")))
        session = provider.open_session(
            client=SimpleNamespace(id="c1"),
            params=SttParams(language="es", vad_threshold=0.3),
            callbacks=SttCallbacks(AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()),
        )
        assert session.partials is value


@pytest.mark.parametrize(
    "reply",
    [
        {"type": "error", "code": "PROTOCOL_UNSUPPORTED", "message": "x"},
        {"type": "error", "code": "AUTH_FAILED", "message": "x"},
        {"type": "error", "code": "QUEUE_FULL", "message": "x"},
        {"type": "error", "code": "TOO_MANY_SESSIONS", "message": "x"},
        {"type": "ready", "protocol_version": 1, "session_id": "s"},  # a protocol 1 server
    ],
)
async def test_failed_handshake_does_not_raise_and_keeps_only_the_code(reply):
    """C2: start() never raises; last_error carries the code (unexpected_frame for v1)."""
    async with FakeTranscriberV2(handshake=reply) as fake:
        s = _session(fake)
        await s.start()
        code = reply.get("code", "unexpected_frame")
        assert s.state == ConnectionState.RECONNECTING
        assert s.status().last_error == f"transcriber_handshake_failed[{code}]"
        await s.close()


async def test_segments_and_partials_accumulate_per_utterance():
    """C3: partials carry the whole utterance so far; the final's text wins."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake)) as r:
        conn = await fake.next_conn()
        await conn.send({"type": "segment", "utterance": 1, "index": 0, "text": " hola"})
        await conn.send({"type": "partial", "utterance": 1, "text": " qué"})
        await conn.send({"type": "segment", "utterance": 1, "index": 1, "text": " qué tal"})
        await conn.final(1, " hola qué tal")
        await _until(lambda: len(r.transcriptions()) == 4)
        assert r.transcriptions() == [
            ("hola", False), ("hola qué", False), ("hola qué tal", False), ("hola qué tal", True),
        ]


async def test_many_utterances_on_one_connection():
    """C4: audio, end, audio, end -> one start, two commits, two finals; the audio right
    after the first commit reaches the server without waiting for its final."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake)) as r:
        conn = await fake.next_conn()
        await r.s.send_audio(FRAME)
        await r.s.send_end()
        await r.s.send_audio(FRAME)  # utterance 2, before final 1
        await conn.wait_for(lambda c: c.frames == 2)
        await conn.final(1, "uno")
        await r.s.send_end()
        await conn.wait_for(lambda c: c.commits == 2)
        await conn.final(2, "dos")
        await _until(lambda: len(r.transcriptions()) == 2)
        assert r.transcriptions() == [("uno", True), ("dos", True)]
        assert [m if isinstance(m, bytes) else m["type"] for m in conn.received] == [
            FRAME, "commit", FRAME, "commit",
        ]
        assert len(fake.conns) == 1
        r.cb.on_incomplete.assert_not_awaited()


async def test_commit_without_audio_delivers_the_empty_final():
    """C5: `end` with no new audio still commits; the empty final reaches the session."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake)) as r:
        conn = await fake.next_conn()
        await r.s.send_end()
        await conn.wait_for(lambda c: c.commits == 1)
        await conn.final(1, "")
        await _until(lambda: r.transcriptions())
        assert r.transcriptions() == [("", True)]
        r.cb.on_incomplete.assert_not_awaited()


@pytest.mark.parametrize(
    ("reason", "reported"),
    [("queue_full", "queue_full"), ("gpu_timeout", "gpu_timeout"), ("decode_error", "decode_error"),
     ("buffer_full", "buffer_full"), ("not a code!", "unknown")],
)
async def test_incomplete_final_reports_before_the_text(reason, reported):
    """C6: complete:false -> on_incomplete(reason) and then the final; reasons sanitised."""
    async with FakeTranscriberV2() as fake:
        s = _session(fake)
        order: list = []
        s._callbacks = SttCallbacks(
            on_transcription=AsyncMock(side_effect=lambda *a: order.append(("t", *a))),
            on_warning=AsyncMock(), on_status=AsyncMock(),
            on_incomplete=AsyncMock(side_effect=lambda *a: order.append(("i", *a))),
        )
        async with _Running(s):
            conn = await fake.next_conn()
            await s.send_audio(FRAME)
            await conn.final(1, "medio", complete=False, reason=reason)
            await _until(lambda: len(order) == 2)
        assert order == [("i", reported), ("t", "medio", True)]


@pytest.mark.parametrize("reason", [None, "endpointing", "silence_timeout"])
async def test_server_side_end_is_a_normal_final(reason):
    """C16: a complete final, whoever closed it, is a normal end; the next audio opens the
    next utterance on the same connection."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake, endpointing_ms=1000)) as r:
        conn = await fake.next_conn()
        await r.s.send_audio(FRAME)
        await conn.wait_for(lambda c: c.frames == 1)
        await conn.final(1, "hola", **({"reason": reason} if reason else {}))
        await _until(lambda: r.transcriptions())
        await r.s.send_audio(FRAME)
        await conn.wait_for(lambda c: c.frames == 2)
        assert r.transcriptions() == [("hola", True)]
        r.cb.on_incomplete.assert_not_awaited()
        r.cb.on_warning.assert_not_awaited()
        assert len(fake.conns) == 1


async def test_end_right_after_an_endpointing_final_adds_only_an_empty_final():
    """C18: the client's `end` crosses a final closed by a pause: the commit still goes out
    and its answer is an empty final (the bridge drops it, D-G3)."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake, endpointing_ms=1000)) as r:
        conn = await fake.next_conn()
        await r.s.send_audio(FRAME)
        await conn.wait_for(lambda c: c.frames == 1)
        await conn.final(1, "enciende la luz", reason="endpointing")
        await r.s.send_end()
        await conn.wait_for(lambda c: c.commits == 1)
        await conn.final(2, "")
        await _until(lambda: len(r.transcriptions()) == 2)
        assert r.transcriptions() == [("enciende la luz", True), ("", True)]


async def test_status_flow_control_warning_and_junk_do_not_end_the_session(caplog):
    """C7: status -> on_status, warning -> on_warning, flow_control/error/unknown/broken
    JSON are absorbed; no frame text is logged."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake)) as r:
        conn = await fake.next_conn()
        with caplog.at_level(logging.DEBUG):
            await conn.send({"type": "status", "state": "busy", "reason": "gpu_saturated"})
            await conn.send({"type": "flow_control", "action": "pause"})
            await conn.send({"type": "warning", "code": "buffer_full", "dropped_chunks": 10,
                             "message": "SECRET-TEXT"})
            await conn.send({"type": "error", "code": "AUDIO_ERROR", "message": "SECRET-TEXT"})
            await conn.send({"type": "mystery", "text": "SECRET-TEXT"})
            await conn.ws.send("{SECRET-TEXT")
            await conn.ws.send("[" * 100_000)  # RecursionError in json.loads
            await conn.ws.send(b"\xff\xfeSECRET-TEXT")  # binary, not UTF-8
            await conn.send({"type": "flow_control", "action": "resume"})
            await conn.send({"type": "status", "state": "ok"})
            await _until(lambda: r.cb.on_status.await_count == 2)
        assert r.cb.on_status.await_args_list == [call("busy", "gpu_saturated"), call("ok", None)]
        r.cb.on_warning.assert_awaited_once_with("buffer_full", "SECRET-TEXT")
        assert r.s.state == ConnectionState.CONNECTED
        assert "SECRET-TEXT" not in caplog.text


@pytest.mark.parametrize("code", [1000, 1011])
async def test_drop_mid_utterance_withholds_it_and_resumes(code):
    """C8: the server closes with an utterance open: phrase_interrupted once, its tail's
    final withheld, a new `start` with the same endpointing, the next utterance is normal."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake, endpointing_ms=800)) as r:
        conn = await fake.next_conn()
        await r.s.send_audio(FRAME)
        await conn.wait_for(lambda c: c.frames == 1)
        await conn.close(code)
        conn2 = await fake.next_conn()
        assert conn2.start == conn.start
        await _until(lambda: r.s._client._is_ready)
        await r.s.send_audio(FRAME)  # the tail of the cut utterance
        await conn2.wait_for(lambda c: c.frames == 1)
        await conn2.send({"type": "partial", "utterance": 1, "text": "luz"})
        await conn2.final(1, "luz")  # without its head: withheld
        await _until(lambda: r.cb.on_warning.await_count)
        r.cb.on_warning.assert_awaited_once_with("phrase_interrupted", None)
        r.cb.on_incomplete.assert_awaited_once_with("phrase_interrupted")
        r.cb.on_transcription.assert_not_awaited()

        await r.s.send_audio(FRAME)
        await r.s.send_end()
        await conn2.wait_for(lambda c: c.commits == 1)
        await conn2.final(2, "apaga la tele")
        await _until(lambda: r.transcriptions())
        assert r.transcriptions() == [("apaga la tele", True)]
        assert r.cb.on_warning.await_count == 1


async def test_server_ended_final_does_not_settle_a_pending_commit():
    """Review round 1, finding 1: utterance A is ended by a pause while the client commits B;
    A's final must not count as B's answer, so a drop before B's final still reports B."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake, endpointing_ms=1000)) as r:
        conn = await fake.next_conn()
        await r.s.send_audio(FRAME)
        await r.s.send_end()  # B's commit, crossing A's server-ended final
        await conn.wait_for(lambda c: c.commits == 1)
        await conn.final(1, "apaga la luz", reason="endpointing")
        await _until(lambda: r.transcriptions())
        await conn.close(1011)  # before B's final
        await fake.next_conn()
        await _until(lambda: r.cb.on_warning.await_count)
        r.cb.on_warning.assert_awaited_once_with("phrase_interrupted", None)
        assert r.transcriptions() == [("apaga la luz", True)]


@pytest.mark.parametrize("reason", ["buffer_full", "queue_full", "gpu_timeout", "decode_error"])
async def test_lossy_final_crossing_a_commit_keeps_it_pending(reason):
    """#542: a loss reason replaces the end reason, so a lossy final may be a server-ended
    utterance and not the answer to our commit. It must not settle the commit: a drop before
    the commit's own final still reports the phrase."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake, endpointing_ms=1000)) as r:
        conn = await fake.next_conn()
        await r.s.send_audio(FRAME)
        await r.s.send_end()  # B's commit, crossing A's lossy server-ended final
        await conn.wait_for(lambda c: c.commits == 1)
        await conn.final(1, "apaga la luz", complete=False, reason=reason)
        await _until(lambda: r.transcriptions())
        assert r.s._client._pending_finals == 1
        r.cb.on_incomplete.assert_awaited_once()  # A's own loss, reported as before
        await conn.close(1011)  # before B's final
        await fake.next_conn()
        await _until(lambda: r.cb.on_warning.await_count)
        r.cb.on_warning.assert_awaited_once_with("phrase_interrupted", None)
        assert r.cb.on_incomplete.await_args_list[-1] == call("phrase_interrupted")


async def test_commit_own_final_settles_it_after_a_lossy_final():
    """Guard for #542: the commit's own final (no loss) still settles it, so a drop after
    both finals has nothing in flight to report."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake, endpointing_ms=1000)) as r:
        conn = await fake.next_conn()
        await r.s.send_audio(FRAME)
        await r.s.send_end()
        await conn.wait_for(lambda c: c.commits == 1)
        await conn.final(1, "apaga la luz", complete=False, reason="buffer_full")
        await conn.final(2, "y la tele")
        await _until(lambda: len(r.transcriptions()) == 2)
        assert r.s._client._pending_finals == 0
        await conn.close(1011)
        await fake.next_conn()
        await _until(lambda: r.s._client._is_ready)
        r.cb.on_warning.assert_not_awaited()
        assert r.cb.on_incomplete.await_args_list == [call("buffer_full")]


async def test_commit_failing_after_a_reconnect_keeps_the_count(monkeypatch):
    """Round 2, minor 1: the reconnect reset the count before the failed commit's except
    ran; the stale failure must not push it below zero (it would hide the next commit)."""
    from fogar_gateway.services.transcriber_client import TranscriberClient

    c = TranscriberClient(url="x", client_id="c1")
    old, new = AsyncMock(), AsyncMock()
    c.ws, c._is_ready = old, True

    async def send_then_reconnect(*_a, **_k):
        c.ws, c._pending_finals = new, 0  # what connect() does meanwhile
        from websockets.exceptions import ConnectionClosed

        raise ConnectionClosed(None, None)

    monkeypatch.setattr("fogar_gateway.services.transcriber_client.send_or_abort", send_then_reconnect)
    assert await c.send_end() is False
    assert c._pending_finals == 0 and c._is_ready


async def test_rejected_handshake_backs_off_to_degraded(monkeypatch):
    """C2: AUTH_FAILED on every attempt -> growing waits, then DEGRADED (no hot loop)."""
    from fogar_gateway.services import reconnection

    waits: list[float] = []

    async def fake_sleep(d):
        waits.append(d)
        await asyncio.sleep(0)

    monkeypatch.setattr(reconnection, "_sleep", fake_sleep)
    reply = {"type": "error", "code": "AUTH_FAILED", "message": "x"}
    async with FakeTranscriberV2(handshake=reply) as fake:
        s = _session(fake, initial_backoff=0.1, max_backoff=0.4, max_duration=0.5)
        await s.start()
        await asyncio.wait_for(s.run(), 5)
        assert s.state == ConnectionState.DEGRADED
        assert s.status().last_error == "transcriber_handshake_failed[AUTH_FAILED]"
        assert waits and waits == sorted(waits) and waits[0] == 0.1
        await s.close()


async def test_failed_quiet_reopen_takes_the_backoff_path(monkeypatch):
    monkeypatch.setattr(transcriber_reconnecting, "IDLE_GAP_S", 0.1)
    async with FakeTranscriberV2() as fake:
        s = _session(fake)
        states: list = []
        async with _Running(s):
            s.on_state_change = states.append
            conn = await fake.next_conn()
            await asyncio.sleep(0.2)
            fake.handshake = {"type": "error", "code": "QUEUE_FULL", "message": "x"}
            await conn.close(1000)
            await _until(lambda: states)
            assert states[0] == ConnectionState.RECONNECTING


async def test_drop_after_commit_reports_the_utterance_at_once():
    """C8: cut after our commit, before its final: the utterance is gone, said at once."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake)) as r:
        conn = await fake.next_conn()
        await r.s.send_audio(FRAME)
        await r.s.send_end()
        await conn.wait_for(lambda c: c.commits == 1)
        await conn.close(1011)
        await fake.next_conn()
        await _until(lambda: r.cb.on_warning.await_count)
        r.cb.on_incomplete.assert_awaited_once_with("phrase_interrupted")


async def test_idle_close_reopens_quietly(monkeypatch):
    """The server closes a connection with no frame for 30 s (SESSION_TIMEOUT_SEC). Silence
    sent after the last final (a client that streams all the time) is not an utterance in
    flight: it reopens without warnings or state changes. Found against the real v5.1.0."""
    monkeypatch.setattr(transcriber_reconnecting, "IDLE_GAP_S", 0.2)
    async with FakeTranscriberV2() as fake:
        s = _session(fake)
        states: list = []
        async with _Running(s) as r:
            s.on_state_change = states.append
            conn = await fake.next_conn()
            await s.send_audio(FRAME)
            await conn.wait_for(lambda c: c.frames == 1)
            await conn.final(1, "", reason="endpointing")  # closed by a pause, nothing said
            await _until(lambda: r.transcriptions())
            await s.send_audio(FRAME)  # silence after the final
            await conn.wait_for(lambda c: c.frames == 2)
            await asyncio.sleep(0.3)  # then the client goes quiet
            await conn.close(1000)  # the real one shuts the socket down (1006 here)
            conn2 = await fake.next_conn()
            await _until(lambda: s._client._is_ready)
            await s.send_audio(FRAME)
            await conn2.wait_for(lambda c: c.frames == 1)
            await conn2.final(1, "hola")
            await _until(lambda: len(r.transcriptions()) == 2)
            assert r.transcriptions() == [("", True), ("hola", True)]
            r.cb.on_warning.assert_not_awaited()
        assert states == []


async def test_idle_close_with_unfinished_text_reports_it_once(monkeypatch):
    """The client stopped sending mid-utterance: its partial text never got a final."""
    monkeypatch.setattr(transcriber_reconnecting, "IDLE_GAP_S", 0.2)
    async with FakeTranscriberV2() as fake, _Running(_session(fake)) as r:
        conn = await fake.next_conn()
        await r.s.send_audio(FRAME)
        await conn.send({"type": "partial", "utterance": 1, "text": "enciende"})
        await _until(lambda: r.transcriptions())
        await asyncio.sleep(0.3)
        await conn.close(1000)
        await fake.next_conn()
        await _until(lambda: r.s._client._is_ready)
        r.cb.on_warning.assert_awaited_once_with("phrase_interrupted", None)
        assert r.s.state == ConnectionState.CONNECTED


async def test_early_drop_with_nothing_sent_is_not_an_idle_close():
    """A server that closes soon after `ready` takes the backoff path (flap protection)."""
    async with FakeTranscriberV2() as fake:
        s = _session(fake)
        states: list = []
        async with _Running(s):
            s.on_state_change = states.append
            conn = await fake.next_conn()
            await conn.close(1011)
            await fake.next_conn()
            await _until(lambda: s.state == ConnectionState.CONNECTED and states)
        assert states[0] == ConnectionState.RECONNECTING


@pytest.mark.parametrize(
    ("value", "ok"), [(0, True), (200, True), (10000, True), (199, False), (10001, False)]
)
def test_endpointing_setting_matches_the_server_range(value, ok):
    """The server rejects silence_ms outside 200-10000 with INVALID_CONFIG (no `ready`)."""
    from pydantic import ValidationError

    from fogar_gateway.core.config import Settings

    if ok:
        Settings(STT_ENDPOINTING_MS=value)  # accepted
    else:
        with pytest.raises(ValidationError):
            Settings(STT_ENDPOINTING_MS=value)


async def test_token_never_reaches_the_logs(caplog):
    """C9: a sentinel token through success, AUTH_FAILED, a drop and a reconnect."""
    from fogar_gateway.core.logging import pin_websockets_logging

    pin_websockets_logging()  # as main.py does: websockets at DEBUG would dump every frame
    sentinel = "SENTINEL-TOKEN-9f2c"
    with caplog.at_level(logging.DEBUG):
        async with FakeTranscriberV2(token=sentinel) as fake:
            async with _Running(_session(fake, token=sentinel)):
                conn = await fake.next_conn()
                await conn.close(1011)
                await fake.next_conn()
            bad = _session(fake, token=sentinel + "-wrong")
            await bad.start()
            assert bad.status().last_error == "transcriber_handshake_failed[AUTH_FAILED]"
            await bad.close()
    ours = [r for r in caplog.records if not r.name.startswith("websockets.server")]  # the fake's
    assert ours
    assert not [r.name for r in ours if "SENTINEL-TOKEN" in r.getMessage()]
