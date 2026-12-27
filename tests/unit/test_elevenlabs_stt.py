"""Adaptador ElevenLabs STT (WebSocket realtime) contra el upstream falso."""

import asyncio
import logging
import math
import socket
import struct
import time

import pytest
from pydantic import SecretStr

from fogar_gateway.core.config import settings
from fogar_gateway.models.schemas import Client
from fogar_gateway.services.reconnection import ConnectionState
from fogar_gateway.services.speech.elevenlabs import stt as stt_mod
from fogar_gateway.services.speech.elevenlabs.stt import ElevenLabsSttProvider
from fogar_gateway.services.speech.ports import SttCallbacks, SttParams
from tests.fakes.bridge import wait_until
from tests.fakes.elevenlabs_stt import FakeElevenLabsStt

KEY = "fake-el-key-SECRET-0123456789"
USER_TEXT = "frase privada del usuario que supera con mucho los cuarenta caracteres."


def make_settings(url: str, **update):
    base = {
        "ELEVENLABS_API_KEY": SecretStr(KEY),
        "ELEVENLABS_BASE_URL": url,
        "STT_AUDIO_GATE": "off",
        "TRANSCRIBER_RECONNECT_INITIAL_BACKOFF": 0.05,
        "TRANSCRIBER_RECONNECT_MAX_BACKOFF": 0.2,
        "TRANSCRIBER_RECONNECT_MAX_DURATION": 5.0,
    }
    base.update(update)
    return settings.model_copy(update=base)


def frame(samples: int = 1600, amp: float = 0.1) -> bytes:
    """Float32 LE 16 kHz: 1600 muestras = 0,1 s = 3200 bytes PCM16."""
    return struct.pack(
        f"<{samples}f", *[amp * math.sin(i * 0.3) for i in range(samples)]
    )


def silence(samples: int = 1600) -> bytes:
    return struct.pack(f"<{samples}f", *([0.0] * samples))


class Rec:
    def __init__(self):
        self.events: list = []
        self.statuses: list = []
        self.warnings: list = []
        self.states: list = []
        self.incomplete: list = []
        self.settled: list = []  # how many transcriptions had come at each `on_settled`

    def callbacks(self) -> SttCallbacks:
        async def on_incomplete(reason):
            self.incomplete.append(reason)

        async def on_tr(text, final):
            self.events.append((text, final))

        async def on_warn(code, msg):
            self.warnings.append(code)

        async def on_status(state, reason):
            self.statuses.append((state, reason))

        async def on_settled():
            self.settled.append(len(self.events))

        return SttCallbacks(on_tr, on_warn, on_status, on_incomplete, on_settled=on_settled)


async def start_fake(**kw) -> FakeElevenLabsStt:
    fake = FakeElevenLabsStt(api_key=KEY, **kw)
    await fake.start()
    return fake


def open_session(provider, rec: Rec, cid="c1"):
    s = provider.open_session(
        client=Client(id=cid, key_hash="k", is_active=True),
        params=SttParams(language="es", vad_threshold=0.0),
        callbacks=rec.callbacks(),
    )
    s.on_state_change = rec.states.append
    return s




@pytest.fixture(autouse=True)
def consts(monkeypatch):
    """Tiempos de test. DRAIN_S corto: el falso no confirma un commit sin `on_end`, así que
    cada cierre con audio pendiente esperaba el drenado entero (~1 s por test)."""
    monkeypatch.setattr(stt_mod, "IDLE_CLOSE_S", 0.3)
    monkeypatch.setattr(stt_mod, "DRAIN_S", 0.2)


@pytest.fixture
async def env(monkeypatch):
    """`build(fake_kw, **update)` -> (fake, provider, session, rec); `update` admite settings
    y constantes del módulo (IDLE_CLOSE_S, DRAIN_S, ...). Limpia al final."""
    made = []
    fakes = []

    async def build(fake_kw=None, **update):
        for name in [k for k in update if hasattr(stt_mod, k)]:
            monkeypatch.setattr(stt_mod, name, update.pop(name))
        fake = await start_fake(**(fake_kw or {}))
        fakes.append(fake)
        provider = ElevenLabsSttProvider(make_settings(fake.url, **update))
        rec = Rec()
        session = open_session(provider, rec)
        await session.start()
        runner = asyncio.create_task(session.run())
        made.append((session, runner))
        return fake, provider, session, rec

    yield build
    for session, runner in made:
        await session.close()
        await asyncio.gather(runner, return_exceptions=True)
    for fake in fakes:
        await fake.stop()


async def test_query_params_and_header_without_key_in_url(env):
    fake, _p, s, _r = await env()
    await s.send_audio(frame())
    await wait_until(lambda: fake.connections)
    c = fake.connections[0]
    q = c["query"]
    assert c["path"] == "/v1/speech-to-text/realtime"
    assert q["model_id"] == "scribe_v2_realtime"
    assert q["audio_format"] == "pcm_16000"
    assert q["language_code"] == "es"
    assert q["commit_strategy"] == "vad"
    assert q["vad_silence_threshold_secs"] == "1.0"
    assert q["include_timestamps"] == "false"
    # Sin valor explícito no se envía: `false` solo vale en enterprise/trial (visto en real).
    assert "enable_logging" not in q
    assert c["headers"]["xi-api-key"] == KEY
    assert KEY not in c["raw_path"]


async def test_enable_logging_sent_only_when_configured(env):
    fake, _p, s, _r = await env(ENABLE_LOGGING=False)
    await s.send_audio(frame())
    await wait_until(lambda: fake.connections)
    assert fake.connections[0]["query"]["enable_logging"] == "false"


async def test_audio_converted_to_pcm16_base64_and_chunked_at_least_100ms(env):
    fake, _p, s, _r = await env()
    for _ in range(30):
        await s.send_audio(frame(160))  # 10 ms
    await wait_until(lambda: fake.audio_bytes >= 9600)
    assert fake.invalid_audio == []
    assert all(m["audio_bytes"] >= 3200 for m in fake.messages)
    assert fake.messages[0]["sample_rate"] == 16000
    assert all(m["commit"] is False for m in fake.messages)


async def test_lazy_open_no_upstream_without_audio(env):
    fake, p, s, _r = await env()
    await asyncio.sleep(0.4)
    assert fake.connections == []
    assert p.counters()["upstream_opens"] == 0


async def test_connect_buffer_keeps_first_words(env):
    fake, _p, s, _r = await env({"delay_session_started_s": 0.3})
    for _ in range(10):  # 1 s mientras se conecta
        await s.send_audio(frame())
    await wait_until(lambda: fake.audio_bytes >= 32000, 3)
    assert fake.audio_bytes == 32000


async def test_connect_buffer_drops_oldest_beyond_cap(env):
    fake, _p, s, _r = await env(
        {"delay_session_started_s": 0.3}, CONNECT_BUFFER_S=0.5
    )
    for _ in range(10):
        await s.send_audio(frame())
    await wait_until(lambda: fake.audio_bytes >= 16000, 3)
    await asyncio.sleep(0.1)
    assert fake.audio_bytes == 16000


async def test_send_end_commits_without_trailing_silence(env):
    fake, _p, s, rec = await env({"on_end": [("hola", True)]})
    for _ in range(3):
        await s.send_audio(frame())
    await s.send_end()
    await wait_until(lambda: ("hola", True) in rec.events)
    assert fake.commits == 1
    assert fake.audio_bytes == 9600  # nada añadido tras el último audio
    assert fake.messages[-1]["commit"] is True
    await s.send_end()  # sin audio nuevo: no-op
    await asyncio.sleep(0.1)
    assert fake.commits == 1


async def test_commit_throttled_spacing(env):
    fake, _p, s, _r = await env({"on_end": [("x", True)]}, IDLE_CLOSE_S=30.0)
    await s.send_audio(frame())
    await wait_until(lambda: fake.audio_bytes == 3200)
    await s.send_end()
    await s.send_audio(frame())
    await s.send_end()  # demasiado pronto: se difiere
    await wait_until(lambda: fake.commits == 2, 3)
    assert fake.commit_times[1] - fake.commit_times[0] >= 0.95


async def test_idle_close_commits_drains_then_closes(env):
    seen = {}
    fake, _p, s, rec = await env({"on_end": [("fin", True)], "commit_delay_s": 0.2}, DRAIN_S=1.0)

    async def on_tr(text, final):
        seen["open_at_final"] = fake.sockets_open
        rec.events.append((text, final))

    s._cb = SttCallbacks(on_tr, s._cb.on_warning, s._cb.on_status, s._cb.on_incomplete)
    await s.send_audio(frame())
    await wait_until(lambda: ("fin", True) in rec.events, 3)
    assert seen["open_at_final"] == 1  # el final llegó antes de cerrar
    await wait_until(lambda: fake.sockets_open == 0)
    assert fake.commits == 1


async def test_no_new_upstream_until_previous_drained(env):
    fake, _p, s, rec = await env(
        {"on_audio": [("p", False)], "on_end": [("u1", True)], "commit_delay_s": 0.4},
        DRAIN_S=1.0,
    )
    await s.send_audio(frame())
    await wait_until(lambda: fake.commits == 1, 3)  # el reposo inició el drenado
    await s.send_audio(frame())  # llega mientras la anterior drena
    assert len(fake.connections) == 1
    await wait_until(lambda: len(fake.connections) == 2, 3)
    await wait_until(lambda: len(rec.events) >= 3, 3)
    assert rec.events[:3] == [("p", False), ("u1", True), ("p", False)]


async def test_semaphore_full_busy_then_ok_on_acquire(env):
    fake, p, s1, rec1 = await env(MAX_SESSIONS=1)
    rec2 = Rec()
    s2 = open_session(p, rec2, "c2")
    r2 = asyncio.create_task(s2.run())
    await s1.send_audio(frame())
    await wait_until(lambda: fake.connections)
    await s2.send_audio(frame())
    await s2.send_audio(frame())
    assert rec2.statuses == [("busy", "provider_capacity")]  # una sola vez
    assert p.counters()["capacity_refusals"] == 1  # por episodio, no por frame
    await s1.close()
    await wait_until(lambda: not p._sem.locked())
    await s2.send_audio(frame())
    assert rec2.statuses[-1] == ("ok", None)
    await s2.close()
    await asyncio.gather(r2, return_exceptions=True)


async def test_busy_cleared_by_idle_timer(env):
    fake, p, s1, _r1 = await env(MAX_SESSIONS=1)
    rec2 = Rec()
    s2 = open_session(p, rec2, "c2")
    r2 = asyncio.create_task(s2.run())
    await s1.send_audio(frame())
    await wait_until(lambda: fake.connections)
    await s2.send_audio(frame())
    assert rec2.statuses == [("busy", "provider_capacity")]
    await wait_until(lambda: rec2.statuses[-1] == ("ok", None), 3)
    await s2.close()
    await asyncio.gather(r2, return_exceptions=True)


async def test_auth_error_degrades_provider_and_blocks_new_upstreams(env):
    fake, p, s, rec = await env({"error_type": "auth_error"})
    await s.send_audio(frame())
    await wait_until(lambda: p.state == ConnectionState.DEGRADED)
    assert s.state == ConnectionState.DEGRADED
    assert ConnectionState.DEGRADED in rec.states
    n = len(fake.connections)
    s2 = open_session(p, Rec(), "c2")
    assert s2.state == ConnectionState.DEGRADED
    await s2.send_audio(frame())
    await s.send_audio(frame())
    await asyncio.sleep(0.2)
    assert len(fake.connections) == n
    await s2.close()


async def test_bad_key_close_1008_is_auth_failure():
    fake = await start_fake()
    try:
        p = ElevenLabsSttProvider(make_settings(fake.url, ELEVENLABS_API_KEY=SecretStr("wrong")))
        s = open_session(p, Rec())
        await s.send_audio(frame())
        await wait_until(lambda: p.state == ConnectionState.DEGRADED)
        assert p.counters()["auth_errors"] >= 1
        await s.close()
    finally:
        await fake.stop()


async def test_quota_exceeded_degrades_provider(env):
    fake, p, s, _r = await env({"error_type": "quota_exceeded"})
    await s.send_audio(frame())
    await wait_until(lambda: p.state == ConnectionState.DEGRADED)
    assert p.status().last_error == "quota"


async def test_rate_limited_maps_busy_provider_capacity(env):
    fake, p, s, rec = await env({"error_type": "rate_limited"})
    await s.send_audio(frame())
    await wait_until(lambda: ("busy", "provider_capacity") in rec.statuses)
    assert p.state == ConnectionState.CONNECTED
    assert p.counters()["provider_429"] == 1


async def test_unexpected_close_with_audio_reconnects(env):
    fake, _p, s, rec = await env({"drop_after_n_messages": 1})
    for _ in range(3):
        await s.send_audio(frame())
    await wait_until(lambda: ConnectionState.RECONNECTING in rec.states)
    await wait_until(lambda: rec.states[-1] == ConnectionState.CONNECTED, 3)
    assert rec.states[:2] == [ConnectionState.RECONNECTING, ConnectionState.CONNECTED]
    await s.send_audio(frame())
    await wait_until(lambda: len(fake.connections) == 2 and fake.connections[1]["audio_bytes"] > 0)


async def test_drop_with_a_phrase_open_reports_phrase_interrupted(env):
    """#597: the upstream drops while audio is uncommitted: that text is gone."""
    _fake, _p, s, rec = await env({"drop_after_n_messages": 1})
    for _ in range(3):
        await s.send_audio(frame())
    await wait_until(lambda: rec.incomplete)
    await asyncio.sleep(0.2)  # a late duplicate report would show up here
    assert rec.incomplete == ["phrase_interrupted"]


async def test_drop_after_the_commit_before_its_final_reports_phrase_interrupted(env):
    """#597: the commit went out but the upstream drops before the final comes back."""
    _fake, _p, s, rec = await env({"drop_after_n_messages": 2})
    await s.send_audio(frame())
    await s.send_end()  # message 2 is the commit: the fake drops on it, with no final
    await wait_until(lambda: rec.incomplete)
    await asyncio.sleep(0.2)  # a late duplicate report would show up here
    assert rec.incomplete == ["phrase_interrupted"]


async def test_speech_dropped_with_the_semaphore_full_reports_phrase_interrupted(env):
    """#597: no upstream slot is free, so the audio is thrown away: that speech is lost."""
    _fake, _p, s, rec = await env(MAX_SESSIONS=0)
    for _ in range(3):
        await s.send_audio(frame())  # many frames, one report
    await asyncio.sleep(0.2)
    assert rec.statuses == [("busy", "provider_capacity")]
    assert rec.incomplete == ["phrase_interrupted"]


async def test_speech_dropped_during_the_cooldown_reports_phrase_interrupted(env):
    """#597: after a 429 the audio is thrown away until the cooldown ends."""
    _fake, _p, s, rec = await env()
    s._cooldown_until = time.monotonic() + 30
    for _ in range(3):
        await s.send_audio(frame())
    await asyncio.sleep(0.2)
    assert rec.incomplete == ["phrase_interrupted"]


async def test_idle_close_whose_commit_never_gets_its_final_reports_phrase_interrupted(env):
    """#597: our own idle close does not hide a commit that was never answered."""
    fake, _p, s, rec = await env()  # the fake answers no commit
    await s.send_audio(frame())
    await s.send_end()
    await wait_until(lambda: fake.commits == 1)
    await wait_until(lambda: rec.incomplete, 3)  # IDLE_CLOSE_S is 0.3 s here
    await asyncio.sleep(0.2)
    assert rec.incomplete == ["phrase_interrupted"]


async def test_clean_take_reports_nothing_incomplete(env):
    """#597: a final that arrived, then a close we asked for, is not a loss."""
    fake, _p, s, rec = await env({"on_end": [("x", True)]})
    await s.send_audio(frame())
    await s.send_end()
    await wait_until(lambda: ("x", True) in rec.events)
    await s.close()
    assert rec.incomplete == []


async def test_upstream_idle_close_is_silent(env):
    fake, _p, s, rec = await env(
        {"on_end": [("x", True)], "idle_close_s": 0.2}, IDLE_CLOSE_S=30.0
    )
    await s.send_audio(frame())
    await s.send_end()
    await wait_until(lambda: ("x", True) in rec.events)
    await wait_until(lambda: fake.sockets_open == 0, 3)
    await asyncio.sleep(0.3)
    assert rec.states == [] and rec.incomplete == [] and len(fake.connections) == 1
    await s.send_audio(frame())  # el siguiente audio reabre
    await wait_until(lambda: len(fake.connections) == 2)


async def test_gate_energy_forwards_only_speech_and_commits_on_segment_end(env):
    fake, _p, s, rec = await env({"on_end": [("hablado", True)]}, STT_AUDIO_GATE="energy")
    for _ in range(10):
        await s.send_audio(silence())
    await asyncio.sleep(0.2)
    assert fake.connections == [] and fake.audio_bytes == 0
    for _ in range(5):
        await s.send_audio(frame())
    for _ in range(17):  # > 1,5 s de silencio: cierra el segmento
        await s.send_audio(silence())
    await wait_until(lambda: ("hablado", True) in rec.events, 3)
    assert fake.commits == 1
    assert fake.audio_bytes > 0


async def test_no_speech_is_settled_at_end_without_an_upstream(env):
    fake, _p, s, rec = await env(STT_AUDIO_GATE="energy")
    for _ in range(5):
        await s.send_audio(silence())
    await s.send_end()
    assert rec.settled == [0] and fake.connections == []


async def test_silent_tail_is_settled_at_end_without_a_commit(env):
    """The gate already committed the phrase and its final came: `send_end` has nothing to commit
    and says at once that no final can come."""
    fake, _p, s, rec = await env({"on_end": [("hablado", True)]}, STT_AUDIO_GATE="energy")
    for _ in range(5):
        await s.send_audio(frame())
    for _ in range(17):  # > 1,5 s de silencio: la compuerta confirma
        await s.send_audio(silence())
    await wait_until(lambda: rec.settled == [1], 3)  # after the gate commit's final
    await s.send_end()
    assert rec.settled == [1, 1] and fake.commits == 1


async def test_a_last_word_is_settled_only_after_its_final(env):
    fake, _p, s, rec = await env(
        {"on_end": [("sí", True)], "commit_delay_s": 0.3}, STT_AUDIO_GATE="energy", IDLE_CLOSE_S=30.0
    )  # no idle close racing the commit's answer (the fixture's is 0.3 s)
    for _ in range(2):
        await s.send_audio(frame())
    await s.send_end()
    assert rec.settled == []  # the commit is in flight
    await wait_until(lambda: rec.settled, 3)
    assert rec.events == [("sí", True)] and rec.settled == [1]


async def test_insufficient_audio_activity_answers_our_commit(env):
    """The server's VAD committed the phrase (its final came on its own) and our commit of the
    rest is answered with `insufficient_audio_activity`: that is the commit's answer. No empty
    final is made up, and the idle close later is not a lost phrase."""
    fake, _p, s, rec = await env({
        "on_audio": [("hola", True)], "on_audio_after_bytes": 5 * 3200 + 1,
        "commit_reply": "insufficient_audio_activity", "commit_delay_s": 0.2,
    }, STT_AUDIO_GATE="energy", IDLE_CLOSE_S=1.5)
    for _ in range(5):
        await s.send_audio(frame())
    await asyncio.sleep(0.9)  # the server's VAD commits after a silence: its final comes ≥ 1 s later
    await s.send_audio(silence())  # still within the gate's hangover: forwarded
    await wait_until(lambda: ("hola", True) in rec.events, 3)
    await s.send_end()
    await wait_until(lambda: fake.commits == 1)
    assert rec.settled == []  # our commit waits for its answer (`commit_delay_s`)
    await wait_until(lambda: rec.settled, 3)
    assert rec.events == [("hola", True)]
    await wait_until(lambda: fake.sockets_open == 0, 3)  # our idle close
    await asyncio.sleep(0.1)
    assert rec.incomplete == []


async def test_a_late_final_of_an_earlier_phrase_does_not_settle_a_new_last_word(env):
    """Phrase P, a silence its VAD commits, a short word W; P's final comes late, 0.4 s after W,
    and the commit of `end` is answered with `insufficient_audio_activity` (the VAD took W too)
    before W's final: not settled until W's final comes."""
    fake, _p, s, rec = await env(
        {"commit_reply": "insufficient_audio_activity"}, STT_AUDIO_GATE="energy", IDLE_CLOSE_S=5.0
    )
    for f in [frame()] * 5 + [silence()] * 11 + [frame()] * 2:  # P, 1.1 s (< hangover), W
        await s.send_audio(f)
    await wait_until(lambda: s._conn is not None and s._conn.ready.is_set())
    await asyncio.sleep(0.4)
    await s._on_message(s._conn, {"message_type": "committed_transcript", "text": "P"})
    await s.send_end()
    await wait_until(lambda: s._conn.final.is_set(), 3)  # the commit's answer came
    await asyncio.sleep(0.1)
    assert rec.settled == []
    await asyncio.sleep(0.5)  # W's own final, ≥ VAD_SILENCE_S after W
    await s._on_message(s._conn, {"message_type": "committed_transcript", "text": "W"})
    assert rec.events == [("P", True), ("W", True)] and rec.settled == [2]


async def test_counters_count_audio_seconds(env):
    fake, p, s, _r = await env()
    for _ in range(5):
        await s.send_audio(frame())
    await wait_until(lambda: fake.audio_bytes == 16000)
    assert p.counters()["upstream_opens"] == 1
    assert p.counters()["audio_seconds_sent"] == pytest.approx(0.5)


async def test_close_idempotent_releases_semaphore_once(env):
    fake, p, s, _r = await env(MAX_SESSIONS=2)
    await s.send_audio(frame())
    await wait_until(lambda: fake.connections)
    assert p._sem._value == 1
    await s.close()
    await s.close()
    await wait_until(lambda: p._sem._value == 2)
    await asyncio.sleep(0.1)
    assert p._sem._value == 2


async def test_no_key_or_text_in_logs_at_debug(env, caplog):
    fake, _p, s, rec = await env(
        {"on_audio": [(USER_TEXT, True)], "error_type": "commit_throttled"}
    )
    with caplog.at_level(logging.DEBUG):
        await s.send_audio(frame())
        await wait_until(lambda: rec.events)
        await asyncio.sleep(0.1)
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert KEY not in logged and USER_TEXT not in logged


async def test_probe_ok_sends_no_audio_and_is_cached():
    fake = await start_fake()
    try:
        p = ElevenLabsSttProvider(make_settings(fake.url))
        assert await p.probe() is True
        assert await p.probe() is True
        assert len(fake.connections) == 1 and fake.messages == []
        assert fake.connections[0]["headers"]["xi-api-key"] == KEY
    finally:
        await fake.stop()


async def test_probe_bad_key_marks_auth_failed_and_start_never_raises():
    fake = await start_fake()
    try:
        p = ElevenLabsSttProvider(make_settings(fake.url, ELEVENLABS_API_KEY=SecretStr("bad")))
        await p.start()
        assert p.state == ConnectionState.DEGRADED
        assert await p.probe() is False
        assert len(fake.connections) == 1
    finally:
        await fake.stop()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    p2 = ElevenLabsSttProvider(make_settings(f"ws://127.0.0.1:{port}"))
    await p2.start()
    assert p2.state == ConnectionState.RECONNECTING


async def test_probe_hung_handshake_is_failure_not_healthy(monkeypatch):
    monkeypatch.setattr(stt_mod, "PROBE_CONNECT_TIMEOUT_S", 0.3)

    async def handle(reader, writer):
        try:
            await reader.read()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        p = ElevenLabsSttProvider(make_settings(f"ws://127.0.0.1:{port}"))
        t0 = time.monotonic()
        assert await p.probe() is False
        assert time.monotonic() - t0 < 2.0
        assert p.state == ConnectionState.RECONNECTING
    finally:
        server.close()


async def test_partial_transcript_updates_last_transcript_at(env):
    fake, p, s, _r = await env()
    from fogar_gateway.services.speech.elevenlabs.stt import _Upstream

    up = _Upstream()
    assert s.last_transcript_at is None
    await s._on_message(up, {"message_type": "partial_transcript", "text": ""})
    assert s.last_transcript_at is None  # un parcial vacío no es actividad
    await s._on_message(up, {"message_type": "partial_transcript", "text": "hola"})
    assert s.last_transcript_at is not None


async def test_bridge_watchdog_not_triggered_by_partials_without_commit(env, monkeypatch, make_bridge):
    """Habla continua: llegan parciales pero ningún commit; el watchdog no puede dar strikes."""
    from unittest.mock import AsyncMock

    import fogar_gateway.services.bridge as bridge_module
    from fogar_gateway.models.schemas import ClientConfig
    from fogar_gateway.services.speech.elevenlabs.stt import _Upstream
    from tests.fakes.bridge import sent

    monkeypatch.setattr(bridge_module, "_WATCHDOG_POLL_S", 0.05)
    _fake, _p, s, _r = await env()
    config = ClientConfig(silence_timeout_s=0.1)
    bridge, ws = make_bridge(input_mode="audio", config=config, transcriber=s)
    bridge._audio_burst_start = time.monotonic()
    bridge._last_audio_at = float("inf")
    bridge.close_all = AsyncMock()
    up = _Upstream()

    task = asyncio.create_task(bridge._transcription_watchdog())
    try:
        end = time.monotonic() + 0.5  # > silence_timeout_s + 2 x poll
        while time.monotonic() < end:
            await s._on_message(up, {"message_type": "partial_transcript", "text": "hablando"})
            await asyncio.sleep(0.02)
        degraded = [m for m in await sent(bridge) if m.get("state") == "degraded"]
        assert degraded == []
        bridge.close_all.assert_not_awaited()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_permit_released_before_respawn_no_spurious_busy_at_limit(env):
    fake, p, s, rec = await env(
        {"on_audio": [("p", False)], "on_end": [("u1", True)], "commit_delay_s": 0.4},
        MAX_SESSIONS=1,
        DRAIN_S=1.0,
    )
    await s.send_audio(frame())
    await wait_until(lambda: fake.commits == 1, 3)  # el reposo inició el drenado
    await s.send_audio(frame())  # llega mientras drena: queda en el búfer
    await wait_until(lambda: len(fake.connections) == 2, 3)
    await wait_until(lambda: fake.connections[1]["audio_bytes"] >= 3200, 3)
    assert rec.statuses == []
    assert p.counters()["capacity_refusals"] == 0


async def test_concurrent_send_audio_during_reopen_opens_one_upstream(env):
    fake, p, s, rec = await env(MAX_SESSIONS=2)

    async def slow_status(state, reason):
        rec.statuses.append((state, reason))
        await asyncio.sleep(0.05)

    s._cb = SttCallbacks(s._cb.on_transcription, s._cb.on_warning, slow_status, s._cb.on_incomplete)
    s._busy = True
    s._busy_cause = "sem"
    await asyncio.gather(s.send_audio(frame()), s.send_audio(frame()))
    await wait_until(lambda: fake.connections)
    await asyncio.sleep(0.2)
    assert len(fake.connections) == 1
    assert p._sem._value == 1


async def test_reopen_after_exhaustion_restores_session(env):
    fake, p, s, rec = await env(
        {"drop_after_n_messages": 2},
        TRANSCRIBER_RECONNECT_MAX_DURATION=0.1,
    )
    await s.send_audio(frame())
    await wait_until(lambda: len(fake.messages) == 1)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        dead = sock.getsockname()[1]
    live_base = p._base
    p._base = f"ws://127.0.0.1:{dead}"
    await s.send_audio(frame())
    await wait_until(lambda: s.state == ConnectionState.DEGRADED, 5)
    p._base = live_base
    fake2 = await start_fake()
    try:
        p._base = fake2.url
        await s.send_audio(frame())
        await wait_until(lambda: s.state == ConnectionState.CONNECTED, 5)
        assert rec.states[-1] == ConnectionState.CONNECTED
        assert p.state == ConnectionState.CONNECTED
    finally:
        await s.close()
        await fake2.stop()


async def test_capacity_refusal_counted_once_per_episode(env):
    fake, p, s1, _r1 = await env(MAX_SESSIONS=1)
    s2 = open_session(p, Rec(), "c2")
    r2 = asyncio.create_task(s2.run())
    await s1.send_audio(frame())
    await wait_until(lambda: fake.connections)
    for _ in range(5):
        await s2.send_audio(frame())
    assert p.counters()["capacity_refusals"] == 1
    await s2.close()
    await asyncio.gather(r2, return_exceptions=True)


async def test_provider_warning_is_not_forwarded_as_degradation(env, caplog):
    """En real, ElevenLabs avisa en cada sesión (p. ej. zero retention no aplicado): no es
    una degradación del servicio, así que no llega al cliente."""
    stt_mod._warning_logged[0] = False
    caplog.set_level(logging.INFO, logger=stt_mod.__name__)
    fake, _p, s, rec = await env(fake_kw={"error_type": "warning", "close_after_error": False})
    await s.send_audio(frame())
    await wait_until(lambda: fake.audio_bytes > 0)
    await asyncio.sleep(0.1)
    assert rec.warnings == []
    assert rec.statuses == []
    assert "aviso informativo del proveedor" in caplog.text


# --- #221: tareas de fondo supervisadas y cierre cancelado ---------------------------


def _failure_logged(caplog, secret: str) -> bool:
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert secret not in logged
    return any(
        r.levelname == "WARNING" and "RuntimeError" in r.getMessage() for r in caplog.records
    )


async def test_spawned_task_failure_is_logged_by_type(env, caplog):
    _fake, _p, s, _r = await env()

    async def boom():
        raise RuntimeError("texto-secreto")

    with caplog.at_level(logging.DEBUG):
        s._spawn(boom())
        await asyncio.sleep(0.05)
    assert _failure_logged(caplog, "texto-secreto")


async def test_upstream_task_failure_is_logged_by_type(env, caplog, monkeypatch):
    _fake, p, s, _r = await env()

    async def boom(_up):
        raise RuntimeError("texto-secreto")

    monkeypatch.setattr(s, "_life_main", boom)
    with caplog.at_level(logging.DEBUG):
        await s.send_audio(frame())
        await wait_until(lambda: s._life is not None and s._life.done())
        await asyncio.sleep(0.01)
    assert _failure_logged(caplog, "texto-secreto")
    assert p._sem._value == stt_mod.MAX_SESSIONS  # el permiso se libera igual


async def test_idle_loop_failure_is_logged_by_type(caplog, monkeypatch):
    provider = ElevenLabsSttProvider(make_settings("ws://127.0.0.1:9"))
    s = open_session(provider, Rec())

    async def boom():
        raise RuntimeError("texto-secreto")

    monkeypatch.setattr(s, "_idle_loop", boom)
    with caplog.at_level(logging.DEBUG):
        runner = asyncio.create_task(s.run())
        await asyncio.sleep(0.05)
        await s.close()
        await runner
    assert _failure_logged(caplog, "texto-secreto")


async def test_close_does_not_swallow_callers_cancellation(env, monkeypatch):
    fake, _p, s, _r = await env()
    await s.send_audio(frame())
    await wait_until(lambda: fake.connections and s._conn is not None and s._conn.ready.is_set())
    life = s._life

    async def no_drain(_up):
        return None  # la conexión sigue viva: close() espera a la tarea `life`

    monkeypatch.setattr(s, "_drain_and_close", no_drain)
    closer = asyncio.create_task(s.close())
    await asyncio.sleep(0.05)
    closer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closer
    assert life is not None and life.done()
    assert s._closed_evt.is_set()


async def test_send_to_an_upstream_that_stops_reading_is_bounded(monkeypatch):
    """E-r6-1: un upstream que deja de leer no cuelga `send_audio` (y con él el bucle de entrada
    de la sesión): el envío vence, se aborta el transporte (el lector ve la caída y reconecta)
    y el trozo sigue en el búfer para la conexión nueva."""
    monkeypatch.setattr(stt_mod, "SEND_TIMEOUT_S", 0.1)

    class Transport:
        aborted = False

        def abort(self):
            self.aborted = True

    class HungWs:
        transport = Transport()

        async def send(self, _data):
            await asyncio.Event().wait()  # drain que no acaba nunca

    p = ElevenLabsSttProvider(make_settings("ws://127.0.0.1:1"))
    s = open_session(p, Rec())
    up = stt_mod._Upstream()
    up.ws = HungWs()
    up.ready.set()
    s._conn = up
    s._buf += b"\x01\x00" * 1600  # 0,1 s: un trozo
    await asyncio.wait_for(s._pump(), 2)  # no lanza: ConnectionClosed lo trata el lector
    assert up.ws.transport.aborted
    assert len(s._buf) == 3200
    s._conn = None
    await s.close()
