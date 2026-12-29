"""Voz sin el WebSocket de conversación (5.0 5c, #412): `/speech/dictation`, `speak` por
`/events` y la voz bajo demanda (`…/messages/{id}/speech`). STT y TTS falsos."""

import asyncio
import base64
import json
import math
import struct
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr
from sqlmodel import Session
from starlette.websockets import WebSocket, WebSocketDisconnect

from fogar_gateway.api import dictation_routes
from fogar_gateway.core.config import settings
from fogar_gateway.db.models import ClientRecord
from fogar_gateway.services import events as ev
from fogar_gateway.services.speech.elevenlabs.stt import ElevenLabsSttProvider
from fogar_gateway.services.speech.fogar import FogarSttProvider
from tests.fakes.elevenlabs_stt import FakeElevenLabsStt
from tests.fakes.orchestrator import OrchestratorEvent
from tests.fakes.speech import FakeTts, FakeTtsStream
from tests.fakes.transcriber_v2 import FakeTranscriberV2
from tests.integration.conftest import CLIENT_ID, VALID_KEY

BEARER = {"authorization": f"Bearer {VALID_KEY}"}
HELLO = {"protocol": 5, "token": VALID_KEY}


class FakeSttSession:
    def __init__(self, callbacks, answer=True, final_text="hola", partials=True, stream=None,
                 final_delay=0.0, incomplete=None, in_run=False):
        self.callbacks = callbacks
        self.answer = answer
        self.final_text = final_text
        self.partials = partials  # the SttSession flag: False = this session streams none
        self.stream = partials if stream is None else stream  # does it send one for this audio?
        self.final_delay = final_delay
        # An `on_incomplete` reason. `phrase_interrupted` is a phrase cut mid-take (no final comes
        # for it); any other is a truncated final, reported just before that final.
        self.incomplete = incomplete
        self.in_run = in_run  # the final is delivered from `run()`, as the real STT task does
        self._end = asyncio.Event()
        self._cut = False
        self.audio = 0
        self.closed = False
        self.later = None
        self.vocabulary_supported = False  # the SttSession flag: a fogar session that took the lists
        self.vocabulary_used = 0  # ...and how many terms it took

    async def start(self):
        pass

    async def send_audio(self, frame):
        self.audio += len(frame)
        if self.incomplete == "phrase_interrupted" and not self._cut:
            self._cut = True
            await self.callbacks.on_incomplete(self.incomplete)
        if self.stream:
            await self.callbacks.on_transcription("ho", False)

    async def _final(self):
        await asyncio.sleep(self.final_delay)
        if self.incomplete and self.incomplete != "phrase_interrupted":
            await self.callbacks.on_incomplete(self.incomplete)
        await self.callbacks.on_transcription(self.final_text, True)

    async def send_end(self):
        if not self.answer:
            return
        if self.in_run:
            self._end.set()
        else:
            self.later = asyncio.create_task(self._final())  # a slow final, like a long chunk

    async def run(self):
        if self.in_run:
            await self._end.wait()
            await self._final()

    async def close(self):
        self.closed = True


class FakeStt:
    def __init__(self, name="fake", answer=True, final_text="hola", **session_kw):
        self.name = name
        self.answer = answer
        self.final_text = final_text
        self.session_kw = session_kw
        self.sessions = []
        self.params = []

    def open_session(self, *, client, params, callbacks):
        self.params.append(params)
        session = FakeSttSession(callbacks, self.answer, self.final_text, **self.session_kw)
        self.sessions.append(session)
        return session


@pytest.fixture
def voice(client, monkeypatch):
    monkeypatch.setattr(settings, "AUDIO_PACING_ENABLED", False)
    monkeypatch.setattr(ev, "STREAM_MAX_S", 1.5)
    stt, tts = FakeStt(), FakeTts()
    client.app.state.speech = SimpleNamespace(stt=stt, tts=tts)
    client.app.state.events.tts = lambda: tts
    return SimpleNamespace(client=client, stt=stt, tts=tts)


# --- Dictado -------------------------------------------------------------------------


def _explained(reason, text_sent):
    """The message that goes right before every 4901 close (#542)."""
    return {"type": "dictation_incomplete", "reason": reason, "text_sent": text_sent}


def _closes(ws):
    """Everything the gateway sends until it closes, and the close code."""
    got = []
    with pytest.raises(WebSocketDisconnect) as exc:
        while True:
            got.append(ws.receive_json())
    return got, exc.value.code


def test_dictation_partials_final_and_close_1000(voice):
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_bytes(b"\x00" * 64)
        assert ws.receive_json() == {"type": "transcription_partial", "text": "ho"}
        ws.send_json({"type": "end"})
        assert ws.receive_json() == {"type": "transcription", "text": "hola"}
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1000
    assert voice.stt.sessions[0].audio == 64 and voice.stt.sessions[0].closed
    assert voice.stt.params[0].endpointing_ms is None  # dictation: the speaker ends it (D-G14)


def test_dictation_empty_final_after_a_partial_closes_1000_at_once(voice, monkeypatch):
    """D-G3/C11: fogar v2 answers `end` with an empty final when the only chunk was dropped:
    no `transcription`, and the take closes without waiting FINAL_S for a final."""
    monkeypatch.setattr(dictation_routes, "FINAL_S", 30.0)
    voice.client.app.state.speech = SimpleNamespace(stt=FakeStt(final_text=""), tts=voice.tts)
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_bytes(b"\x00" * 8)
        assert ws.receive_json()["type"] == "transcription_partial"
        started = time.monotonic()
        ws.send_json({"type": "end"})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1000
    assert time.monotonic() - started < 5.0


def test_dictation_without_partials_waits_for_a_slow_final(voice, monkeypatch):
    """A session without partials never says a phrase is open: the audio sent since the last
    final is. Without that the take closed 1000 after SETTLE_S and dropped the final."""
    monkeypatch.setattr(dictation_routes, "SETTLE_S", 0.05)
    stt = FakeStt(partials=False, final_delay=0.5)
    voice.client.app.state.speech = SimpleNamespace(stt=stt, tts=voice.tts)
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_bytes(b"\x00" * 8)
        ws.send_json({"type": "end"})
        assert ws.receive_json() == {"type": "transcription", "text": "hola"}
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1000


def test_dictation_without_partials_and_without_a_final_is_4901(voice, monkeypatch):
    monkeypatch.setattr(dictation_routes, "FINAL_S", 0.1)
    voice.client.app.state.speech = SimpleNamespace(
        stt=FakeStt(answer=False, partials=False), tts=voice.tts
    )
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_bytes(b"\x00" * 8)
        ws.send_json({"type": "end"})
        got, code = _closes(ws)
    assert code == 4901
    assert got == [_explained("no_final", False)]


def test_dictation_of_a_streaming_session_that_never_answers_end_is_1000(voice, monkeypatch):
    """ElevenLabs-like: it streams partials and does not answer every `end` (its gate dropped a
    silent take). No partial came, so no phrase is open: 1000 after SETTLE_S, not 4901."""
    monkeypatch.setattr(dictation_routes, "SETTLE_S", 0.05)
    monkeypatch.setattr(dictation_routes, "FINAL_S", 30.0)
    voice.client.app.state.speech = SimpleNamespace(
        stt=FakeStt(answer=False, partials=True, stream=False), tts=voice.tts
    )
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_bytes(b"\x00" * 8)
        ws.send_json({"type": "end"})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1000


def test_dictation_with_stt_off_is_4901(voice):
    voice.client.app.state.speech = SimpleNamespace(stt=FakeStt(name="off"), tts=voice.tts)
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        assert ws.receive_json() == _explained("speech_off", False)
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert (exc.value.code, exc.value.reason) == (4901, "speech unavailable")


def test_dictation_with_a_phrase_left_without_its_final_is_4901(voice, monkeypatch):
    monkeypatch.setattr(dictation_routes, "FINAL_S", 0.1)
    voice.client.app.state.speech = SimpleNamespace(stt=FakeStt(answer=False), tts=voice.tts)
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_bytes(b"\x00" * 8)
        assert ws.receive_json()["type"] == "transcription_partial"  # una frase a medias
        ws.send_json({"type": "end"})
        got, code = _closes(ws)
    assert code == 4901
    assert got == [_explained("no_final", False)]


@pytest.mark.parametrize(("incomplete", "reason"), [
    ("buffer_full", "phrase_truncated"), ("phrase_interrupted", "phrase_lost"),
])
def test_dictation_with_lost_text_delivers_it_explains_and_closes_4901(
    voice, incomplete, reason
):
    """#542: the STT says the take lost text. What came still goes out, then the explanation
    (with `text_sent`), then 4901 instead of 1000: the client reviews the text first."""
    voice.client.app.state.speech = SimpleNamespace(
        stt=FakeStt(incomplete=incomplete), tts=voice.tts
    )
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_bytes(b"\x00" * 8)
        assert ws.receive_json()["type"] == "transcription_partial"
        ws.send_json({"type": "end"})
        got, code = _closes(ws)
    assert code == 4901
    assert got == [{"type": "transcription", "text": "hola"}, _explained(reason, True)]


def test_dictation_truncated_final_is_sent_before_the_take_settles(voice, monkeypatch):
    """#542, review: `complete:false` reports `on_incomplete` and then the final, both from the
    STT task. `on_incomplete` must not settle the take: the main path would cancel that task
    while the final's send is suspended, and the client would get `text_sent: true` with no
    text. Here the send is slow; the final must still arrive before the explanation."""
    send_json = WebSocket.send_json

    async def slow(self, data, mode="text"):
        if data.get("type") == "transcription":
            await asyncio.sleep(0.3)
        await send_json(self, data, mode)

    monkeypatch.setattr(WebSocket, "send_json", slow)
    voice.client.app.state.speech = SimpleNamespace(
        stt=FakeStt(incomplete="buffer_full", in_run=True), tts=voice.tts
    )
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_bytes(b"\x00" * 8)
        assert ws.receive_json()["type"] == "transcription_partial"
        ws.send_json({"type": "end"})
        got, code = _closes(ws)
    assert code == 4901
    assert got == [{"type": "transcription", "text": "hola"}, _explained("phrase_truncated", True)]


def test_dictation_without_speech_ends_1000(voice, monkeypatch):
    """Una toma sin habla no es «voz no disponible»: 1000 sin `transcription`."""
    monkeypatch.setattr(dictation_routes, "SETTLE_S", 0.05)
    voice.client.app.state.speech = SimpleNamespace(stt=FakeStt(answer=False), tts=voice.tts)
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_json({"type": "end"})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1000


def _speech(samples=1600):
    return struct.pack(f"<{samples}f", *[0.1 * math.sin(i * 0.3) for i in range(samples)])


def _quiet(samples=1600):
    return struct.pack(f"<{samples}f", *([0.0] * samples))


def test_dictation_with_elevenlabs_closing_the_phrase_before_end_is_1000(voice, monkeypatch):
    """ElevenLabs ya cerró la frase (su VAD/compuerta) antes de `end`: su `send_end` no hace
    nada y no llega otra final. Antes, 4901 a los FINAL_S; ahora 1000, sin repetir la final."""
    from fogar_gateway.services.speech.elevenlabs import stt as stt_mod

    monkeypatch.setattr(stt_mod, "DRAIN_S", 0.3)
    monkeypatch.setattr(dictation_routes, "FINAL_S", 1.0)
    monkeypatch.setattr(dictation_routes, "SETTLE_S", 0.2)
    fake = FakeElevenLabsStt(
        api_key="fake-el-key", on_audio=[("hola", False)], on_end=[("hola qué tal", True)]
    )
    portal = voice.client.portal
    portal.call(fake.start)
    try:
        provider = ElevenLabsSttProvider(settings.model_copy(update={
            "ELEVENLABS_API_KEY": SecretStr("fake-el-key"),
            "ELEVENLABS_BASE_URL": fake.url,
            "STT_AUDIO_GATE": "energy",
        }))
        voice.client.app.state.speech = SimpleNamespace(stt=provider, tts=voice.tts)
        got = []
        with voice.client.websocket_connect("/speech/dictation") as ws:
            ws.send_json(HELLO)
            for frame in [_speech()] * 10 + [_quiet()] * 17:  # > hangover: la compuerta confirma
                ws.send_bytes(frame)
            while not got or got[-1]["type"] != "transcription":
                got.append(ws.receive_json())
            ws.send_json({"type": "end"})
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_text()
        assert exc.value.code == 1000
        assert [e["text"] for e in got if e["type"] == "transcription"] == ["hola qué tal"]
        assert fake.commits == 1
    finally:
        portal.call(fake.stop)


def _elevenlabs_dictation(voice, monkeypatch, frames, pause_at=0, pause=0.4, gate="energy", **fake_kw):
    """A real ElevenLabs STT behind `/speech/dictation` with its default gate: send `frames` (with
    a `pause` s pause before frame `pause_at`), `end`; return (everything sent
    until the close, close code, s from `end` to the close, the fake). SETTLE_S is long here, so
    a take that waits for it shows."""
    from fogar_gateway.services.speech.elevenlabs import stt as stt_mod

    monkeypatch.setattr(stt_mod, "MIN_COMMIT_GAP_S", 0.0)
    monkeypatch.setattr(dictation_routes, "SETTLE_S", 5.0)
    fake = FakeElevenLabsStt(api_key="fake-el-key", **fake_kw)
    portal = voice.client.portal
    portal.call(fake.start)
    try:
        provider = ElevenLabsSttProvider(settings.model_copy(update={
            "ELEVENLABS_API_KEY": SecretStr("fake-el-key"),
            "ELEVENLABS_BASE_URL": fake.url,
            "STT_AUDIO_GATE": gate,
        }))
        voice.client.app.state.speech = SimpleNamespace(stt=provider, tts=voice.tts)
        with voice.client.websocket_connect("/speech/dictation") as ws:
            ws.send_json(HELLO)
            for i, frame in enumerate(frames):
                if pause_at and i == pause_at:
                    time.sleep(pause)
                ws.send_bytes(frame)
            time.sleep(0.3)  # the finals of the audio before `end` have come
            ended = time.monotonic()
            ws.send_json({"type": "end"})
            got, code = _closes(ws)
            return got, code, time.monotonic() - ended, fake
    finally:
        portal.call(fake.stop)


def _texts(got):
    return [e["text"] for e in got if e["type"] == "transcription"]


def test_dictation_with_elevenlabs_and_a_silent_tail_closes_at_once(voice, monkeypatch):
    """The gate committed the phrase and its final came before `end`: no final can come, so the
    take closes 1000 at once instead of after SETTLE_S, without repeating the final."""
    got, code, took, fake = _elevenlabs_dictation(
        voice, monkeypatch, [_speech()] * 10 + [_quiet()] * 17, on_end=[("hola", True)]
    )
    assert code == 1000 and _texts(got) == ["hola"] and fake.commits == 1
    assert took < 2.5  # SETTLE_S is 5 s here; slack for a loaded CI


def test_dictation_with_elevenlabs_and_no_speech_closes_at_once(voice, monkeypatch):
    got, code, took, fake = _elevenlabs_dictation(voice, monkeypatch, [_quiet()] * 10)
    assert code == 1000 and got == [] and fake.connections == []
    assert took < 2.5  # SETTLE_S is 5 s here; slack for a loaded CI


def test_dictation_with_elevenlabs_waits_for_the_final_of_a_last_short_word(voice, monkeypatch):
    """A short word right before `end`, after a phrase whose final already came: `end` commits it
    and the take waits for its (slow) final, which is delivered before the 1000."""
    got, code, took, fake = _elevenlabs_dictation(
        voice, monkeypatch, [_speech()] * 10 + [_quiet()] * 17 + [_speech()] * 2,
        pause_at=27, pause=0.6, on_end=[("sí", True)], commit_delay_s=0.4,
    )
    assert code == 1000 and _texts(got) == ["sí", "sí"] and fake.commits == 2
    assert 0.3 < took < 2.5  # SETTLE_S is 5 s here; slack for a loaded CI


def test_dictation_with_elevenlabs_commit_answered_insufficient_closes_at_once(voice, monkeypatch):
    """The server's VAD committed the phrase before `end` (its final came by itself) and the
    commit `end` sends gets `insufficient_audio_activity`: that answers it, close 1000 at once."""
    got, code, took, fake = _elevenlabs_dictation(
        voice, monkeypatch, [_speech()] * 10 + [_quiet()] * 3, pause_at=10, pause=0.9,
        on_audio=[("ho", False), ("hola", True)], on_audio_after_bytes=10 * 3200 + 1,
        commit_reply="insufficient_audio_activity", commit_delay_s=0.2,
    )
    assert code == 1000 and _texts(got) == ["hola"] and fake.commits == 1
    assert 0.15 < took < 2.5  # SETTLE_S is 5 s here; slack for a loaded CI


@pytest.mark.parametrize("text", ["hola", ""])
def test_dictation_with_elevenlabs_and_no_gate_closes_on_the_answer_to_its_commit(
    voice, monkeypatch, text
):
    """Gate `off`: the trailing silence is sent too, so `end` commits it and the take closes when
    that commit is answered (with text or an empty `committed_transcript`), not before it and not
    after SETTLE_S."""
    got, code, took, fake = _elevenlabs_dictation(
        voice, monkeypatch, [_speech()] * 10 + [_quiet()] * 5, gate="off",
        on_end=[(text, True)], commit_delay_s=0.4,
    )
    assert code == 1000 and _texts(got) == [text] * bool(text) and fake.commits == 1
    assert 0.35 < took < 2.5  # SETTLE_S is 5 s here; slack for a loaded CI


def test_dictation_with_an_elevenlabs_drop_mid_take_closes_4901_phrase_lost(voice, monkeypatch):
    """#597: ElevenLabs drops on the commit, before its final, with no partial pending. The take must
    not close 1000 (the client would auto-send incomplete text): 4901 with `phrase_lost`."""
    from fogar_gateway.services.speech.elevenlabs import stt as stt_mod

    monkeypatch.setattr(stt_mod, "DRAIN_S", 0.3)
    # The drop arrives with the commit that `end` triggers (message 2), so it is deterministic.
    fake = FakeElevenLabsStt(api_key="fake-el-key", drop_after_n_messages=2)
    portal = voice.client.portal
    portal.call(fake.start)
    try:
        provider = ElevenLabsSttProvider(settings.model_copy(update={
            "ELEVENLABS_API_KEY": SecretStr("fake-el-key"),
            "ELEVENLABS_BASE_URL": fake.url,
            "STT_AUDIO_GATE": "off",
            "TRANSCRIBER_RECONNECT_INITIAL_BACKOFF": 0.05,
        }))
        voice.client.app.state.speech = SimpleNamespace(stt=provider, tts=voice.tts)
        with voice.client.websocket_connect("/speech/dictation") as ws:
            ws.send_json(HELLO)
            ws.send_bytes(_speech())
            ws.send_json({"type": "end"})
            got, code = _closes(ws)
        assert code == 4901
        assert got == [_explained("phrase_lost", False)]
    finally:
        portal.call(fake.stop)


FRAME = b"\0" * 640  # 20 ms of float32 silence, as the transcriber fake takes it


def _fogar_dictation(voice, portal):
    """A real fogar STT provider behind `/speech/dictation`, against the scriptable transcriber."""
    fake = FakeTranscriberV2()
    portal.call(fake.__aenter__)
    provider = FogarSttProvider(settings.model_copy(update={
        "TRANSCRIBER_WS_URL": fake.url, "TRANSCRIBER_RECONNECT_INITIAL_BACKOFF": 0.05,
    }))
    voice.client.app.state.speech = SimpleNamespace(stt=provider, tts=voice.tts)
    return fake


def test_dictation_of_a_clean_fogar_take_closes_1000(voice):
    portal = voice.client.portal
    fake = _fogar_dictation(voice, portal)
    try:
        with voice.client.websocket_connect("/speech/dictation") as ws:
            ws.send_json(HELLO)
            ws.send_bytes(FRAME)
            conn = portal.call(fake.next_conn)
            portal.call(conn.wait_for, lambda c: c.frames == 1)
            portal.call(conn.send, {"type": "partial", "utterance": 1, "text": "ho"})
            assert ws.receive_json() == {"type": "transcription_partial", "text": "ho"}
            ws.send_json({"type": "end"})
            portal.call(conn.wait_for, lambda c: c.commits == 1)
            portal.call(conn.final, 1, "hola")
            got, code = _closes(ws)
        assert code == 1000
        assert got == [{"type": "transcription", "text": "hola"}]  # no explanation
    finally:
        portal.call(fake.__aexit__, None, None, None)


def _another_phrase_ends_after_end(voice, portal, fake, committed_final):
    """#599: a phrase is open; `end` goes out; then the transcriber delivers the final of ANOTHER
    phrase (it ended server-side, `reason: endpointing`), and only later (or never) the one that
    answers our `end`. Returns what the client got and the close code."""
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_bytes(FRAME)
        conn = portal.call(fake.next_conn)
        portal.call(conn.wait_for, lambda c: c.frames == 1)
        portal.call(conn.send, {"type": "partial", "utterance": 2, "text": "ad"})
        assert ws.receive_json()["type"] == "transcription_partial"
        ws.send_json({"type": "end"})
        portal.call(conn.wait_for, lambda c: c.commits == 1)
        portal.call(conn.send, {  # a server-ended final carries `reason`; ours (a `commit`) does not
            "type": "final", "utterance": 1, "text": "hola", "complete": True, "reason": "endpointing"
        })
        assert ws.receive_json() == {"type": "transcription", "text": "hola"}
        time.sleep(0.3)  # the take must still be open: the phrase we committed has no final yet
        if committed_final:
            portal.call(conn.final, 2, "adiós")
        return _closes(ws)


def test_dictation_waits_for_the_committed_phrase_after_another_phrases_final(voice):
    portal = voice.client.portal
    fake = _fogar_dictation(voice, portal)
    try:
        got, code = _another_phrase_ends_after_end(voice, portal, fake, committed_final=True)
        assert code == 1000
        assert got == [{"type": "transcription", "text": "adiós"}]
    finally:
        portal.call(fake.__aexit__, None, None, None)


def test_dictation_whose_committed_phrase_never_gets_its_final_is_4901_no_final(
    voice, monkeypatch
):
    """Another phrase's final must not stand in for ours: without ours, the take is not 1000."""
    monkeypatch.setattr(dictation_routes, "FINAL_S", 0.6)
    portal = voice.client.portal
    fake = _fogar_dictation(voice, portal)
    try:
        got, code = _another_phrase_ends_after_end(voice, portal, fake, committed_final=False)
        assert code == 4901
        assert got == [_explained("no_final", True)]
    finally:
        portal.call(fake.__aexit__, None, None, None)


def test_dictation_with_a_server_ended_final_before_end_closes_1000_promptly(voice):
    """#599: the server ended the phrase (`endpointing`) BEFORE `end`. Our commit then gets an
    empty final with no reason: it settles the take at once, with no `no_final` wait."""
    portal = voice.client.portal
    fake = _fogar_dictation(voice, portal)
    try:
        with voice.client.websocket_connect("/speech/dictation") as ws:
            ws.send_json(HELLO)
            ws.send_bytes(FRAME)
            conn = portal.call(fake.next_conn)
            portal.call(conn.wait_for, lambda c: c.frames == 1)
            portal.call(conn.send, {
                "type": "final", "utterance": 1, "text": "hola", "complete": True, "reason": "endpointing"
            })
            assert ws.receive_json() == {"type": "transcription", "text": "hola"}
            started = time.monotonic()
            ws.send_json({"type": "end"})
            portal.call(conn.wait_for, lambda c: c.commits == 1)
            portal.call(conn.final, 2, "")
            got, code = _closes(ws)
        assert (got, code) == ([], 1000)
        assert time.monotonic() - started < dictation_routes.SETTLE_S
    finally:
        portal.call(fake.__aexit__, None, None, None)


@pytest.mark.parametrize("when", ["mid_take", "after_commit"])
def test_dictation_with_a_transcriber_drop_closes_4901_never_1000(voice, when):
    """#542: the transcriber drops (1011) while a phrase is open or after its commit. The
    phrase is gone, so the take closes 4901 (review the text) and not 1000 (send it)."""
    portal = voice.client.portal
    fake = _fogar_dictation(voice, portal)
    try:
        with voice.client.websocket_connect("/speech/dictation") as ws:
            ws.send_json(HELLO)
            ws.send_bytes(FRAME)
            conn = portal.call(fake.next_conn)
            portal.call(conn.wait_for, lambda c: c.frames == 1)
            portal.call(conn.send, {"type": "partial", "utterance": 1, "text": "ho"})
            assert ws.receive_json()["type"] == "transcription_partial"
            if when == "after_commit":
                ws.send_json({"type": "end"})
                portal.call(conn.wait_for, lambda c: c.commits == 1)
            portal.call(conn.close, 1011)  # after a commit the take ends at once, before any reopen
            if when == "mid_take":
                conn2 = portal.call(fake.next_conn)
                time.sleep(0.3)  # let the new connection become ready
                ws.send_bytes(FRAME)  # the tail of the cut phrase
                ws.send_json({"type": "end"})
                portal.call(conn2.wait_for, lambda c: c.commits == 1)
                portal.call(conn2.final, 1, "luz")  # without its head: withheld
            got, code = _closes(ws)
        assert code == 4901
        # Nothing truncated is shown, and the empty box is explained: the phrase was lost.
        assert [m for m in got if m["type"] == "transcription"] == []
        assert got[-1] == _explained("phrase_lost", False)
    finally:
        portal.call(fake.__aexit__, None, None, None)


def test_a_second_dictation_of_the_device_closes_the_first(voice):
    with voice.client.websocket_connect("/speech/dictation") as first:
        first.send_json(HELLO)
        first.send_bytes(b"\x00" * 8)
        first.receive_json()  # ya está registrado
        with voice.client.websocket_connect("/speech/dictation") as second:
            second.send_json(HELLO)
            assert first.receive_json() == _explained("replaced", False)
            with pytest.raises(WebSocketDisconnect) as exc:
                first.receive_text()
            assert exc.value.code == 4901
            second.send_bytes(b"\x00" * 8)
            assert second.receive_json()["type"] == "transcription_partial"


def test_revoking_the_device_closes_its_dictation_4200(voice, admin_headers):
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_bytes(b"\x00" * 8)
        ws.receive_json()
        r = voice.client.patch(
            f"/home/devices/{CLIENT_ID}", json={"is_active": False}, headers=admin_headers
        )
        assert r.status_code == 200, r.text
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert (exc.value.code, exc.value.reason) == (4200, "credential revoked")
    assert dictation_routes._live == {}


def test_losing_the_right_to_dictate_closes_an_open_dictation_4011(voice, admin_headers, monkeypatch):
    """Como `/ws/stream`: un dictado abierto se relee cada `SESSION_REVALIDATE_INTERVAL_S`; sin
    `conversations:write` (scopes, rol o permisos del rol) se cierra, y no sigue gastando el STT."""
    monkeypatch.setattr(settings, "SESSION_REVALIDATE_INTERVAL_S", 0.05)
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_bytes(b"\x00" * 8)
        ws.receive_json()
        r = voice.client.patch(
            f"/home/devices/{CLIENT_ID}", json={"scopes": ["conversations:read"]}, headers=admin_headers
        )
        assert r.status_code == 200, r.text
        with pytest.raises(WebSocketDisconnect) as exc:
            while True:
                ws.receive_text()
    assert exc.value.code == 4011
    assert dictation_routes._live == {}


@pytest.mark.parametrize(("hello", "code"), [
    ({"protocol": 5, "token": "nope"}, 4010),
    ({"protocol": 4, "token": VALID_KEY}, 4003),
    ({"protocol": 5}, 4000),
])
def test_dictation_handshake_closes(voice, hello, code):
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(hello)
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == code


def test_dictation_needs_write(voice, db_engine):
    with Session(db_engine) as s:
        rec = s.get(ClientRecord, CLIENT_ID)
        rec.scopes = json.dumps(["conversations:read"])
        s.add(rec)
        s.commit()
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 4011


# --- Voz de la respuesta por /events ---------------------------------------------------


def test_speak_sends_audio_events_before_turn_end(voice, mock_orchestrator):
    client = voice.client
    conv = client.post("/conversations", json={}, headers=BEARER).json()

    async def stream(text, session_key=None):
        yield OrchestratorEvent(type="token", content="hola")
        yield OrchestratorEvent(type="status", content="done")

    mock_orchestrator.stream_response = stream
    got: list[dict] = []
    with client.stream("GET", "/events", headers=BEARER) as s:
        lines = s.iter_lines()
        for line in lines:
            if line.startswith("data: ") and json.loads(line[6:])["type"] == "ready":
                break
        r = client.post(f"/conversations/{conv['id']}/messages",
                        json={"text": "hola", "speak": True}, headers=BEARER)
        assert r.status_code == 202
        for line in lines:
            if line.startswith("data: "):
                got.append(json.loads(line[6:]))
                if got[-1]["type"] == "turn_end":
                    break
    kinds = [e["type"] for e in got if e["type"] != "message"]
    assert kinds.index("audio") < kinds.index("turn_end")
    audio = next(e for e in got if e["type"] == "audio")
    assert base64.b64decode(audio["data"]) and audio["conversation"] == conv["id"]
    assert voice.tts.streams[0].text == ["hola"] and voice.tts.streams[0].ended


def test_without_speak_there_is_no_audio(voice, mock_orchestrator):
    client = voice.client
    conv = client.post("/conversations", json={}, headers=BEARER).json()

    async def stream(text, session_key=None):
        yield OrchestratorEvent(type="token", content="hola")
        yield OrchestratorEvent(type="status", content="done")

    mock_orchestrator.stream_response = stream
    with client.stream("GET", "/events", headers=BEARER) as s:
        lines = s.iter_lines()
        types = []
        for line in lines:
            if line.startswith("data: "):
                kind = json.loads(line[6:])["type"]
                if kind == "ready":
                    client.post(f"/conversations/{conv['id']}/messages", json={"text": "x"},
                                headers=BEARER)
                types.append(kind)
                if kind == "turn_end":
                    break
    assert "audio" not in types and voice.tts.streams == []


# --- Voz bajo demanda ------------------------------------------------------------------


def _history(mock_orchestrator):
    rows = [
        {"role": "user", "content": "hola", "timestamp": 1, "__openclaw": {"id": "u1"}},
        {"role": "assistant", "content": "buenas", "timestamp": 2, "__openclaw": {"id": "a1"}},
    ]
    mock_orchestrator.request = AsyncMock(return_value={"messages": rows, "hasMore": False})


def test_speech_of_an_answer_streams_its_audio(voice, mock_orchestrator):
    _history(mock_orchestrator)
    conv = voice.client.post("/conversations", json={}, headers=BEARER).json()
    r = voice.client.post(f"/conversations/{conv['id']}/messages/a1/speech", headers=BEARER)
    assert r.status_code == 200 and r.content
    assert r.headers["content-type"].startswith("audio/L16")
    assert voice.tts.streams[0].text == ["buenas"]


def test_speech_of_a_user_message_or_without_tts(voice, mock_orchestrator):
    _history(mock_orchestrator)
    conv = voice.client.post("/conversations", json={}, headers=BEARER).json()
    path = f"/conversations/{conv['id']}/messages"
    assert voice.client.post(f"{path}/u1/speech", headers=BEARER).status_code == 404
    assert voice.client.post(f"{path}/nope/speech", headers=BEARER).status_code == 404
    voice.client.app.state.speech = SimpleNamespace(stt=voice.stt, tts=FakeTts(up=False))
    r = voice.client.post(f"{path}/a1/speech", headers=BEARER)
    assert r.status_code == 503 and r.json()["detail"] == "tts_unavailable"


def test_speech_on_demand_closes_a_tts_that_fails_half_way(voice, mock_orchestrator):
    """Conectado y caído al mandarle el texto: 503 y el stream (de pago) cerrado."""
    _history(mock_orchestrator)
    conv = voice.client.post("/conversations", json={}, headers=BEARER).json()

    class Broken(FakeTtsStream):
        async def send_text_chunk(self, text):
            raise RuntimeError("upstream")

    voice.tts.connect = AsyncMock(return_value=(broken := Broken()))
    r = voice.client.post(f"/conversations/{conv['id']}/messages/a1/speech", headers=BEARER)
    assert r.status_code == 503 and r.json()["detail"] == "tts_unavailable"
    assert broken.closed


def test_speech_on_demand_gives_up_on_a_stalled_tts(voice, mock_orchestrator, monkeypatch):
    """Un TTS que deja de dar audio no deja la respuesta (ni su conexión) abierta sin tope."""
    monkeypatch.setattr(settings, "PUSH_TTS_DRAIN_TIMEOUT_S", 0.2)
    _history(mock_orchestrator)
    conv = voice.client.post("/conversations", json={}, headers=BEARER).json()

    class Stalled(FakeTtsStream):
        async def get_audio_stream(self):
            yield b"\x01\x02"
            await asyncio.sleep(60)
            yield b"never"

    voice.tts.connect = AsyncMock(return_value=(stalled := Stalled()))
    r = voice.client.post(f"/conversations/{conv['id']}/messages/a1/speech", headers=BEARER)
    assert r.status_code == 200 and r.content == b"\x01\x02"
    assert stalled.closed


def test_dictation_stt_failure_is_explained_and_closes_1011(voice):
    """The 1011 of an STT failure mid-take is explained too: no empty box without a reason."""
    class Broken(FakeSttSession):
        async def send_audio(self, frame):
            raise RuntimeError("upstream")

    class BrokenStt(FakeStt):
        def open_session(self, *, client, params, callbacks):
            return Broken(callbacks)

    voice.client.app.state.speech = SimpleNamespace(stt=BrokenStt(), tts=voice.tts)
    with voice.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json(HELLO)
        ws.send_bytes(b"\x00" * 8)
        assert ws.receive_json() == _explained("stt_failed", False)
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert (exc.value.code, exc.value.reason) == (1011, "internal error")
