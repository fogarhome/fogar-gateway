"""STT_FALLBACK (JGW task 2026-12-10, C12, C13; D-G4, D-G5, D-G6)."""

import asyncio
import logging
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from fogar_gateway.services.reconnection import ConnectionState, ServiceStatus
from fogar_gateway.services.speech import factory
from fogar_gateway.services.speech.fallback import FallbackSttProvider
from fogar_gateway.services.speech.ports import SttCallbacks, SttCapabilities, SttParams


async def _noop(*_a):
    return None


CBS = SttCallbacks(on_transcription=_noop, on_warning=_noop, on_status=_noop, on_incomplete=_noop)
PARAMS = SttParams(language="es", vad_threshold=0.0)
CLIENT = SimpleNamespace(id="c1")


class _Session:
    def __init__(self, provider, connects: bool, last_error: str | None):
        self.provider = provider
        self.state = ConnectionState.DEGRADED
        self.on_state_change = None
        self.last_transcript_at = None
        self.partials = provider.partials
        self._connects, self._last_error = connects, last_error
        self.closed = False
        self.audio: list[bytes] = []

    async def start(self):
        self.state = ConnectionState.CONNECTED if self._connects else ConnectionState.RECONNECTING

    def status(self):
        return ServiceStatus("transcriber", self.state, None, 0, self._last_error)

    async def send_audio(self, frame):
        self.audio.append(frame)

    async def send_end(self):
        return None

    async def run(self):
        return None

    async def close(self):
        self.closed = True


class _Provider:
    def __init__(self, name, warmup=0.0, ready=True, connects=True, last_error=None, probe_s=0.0,
                 partials=True):
        self.name = name
        self.partials = partials
        self.capabilities = SttCapabilities(warmup_s=warmup)
        self.state = ConnectionState.CONNECTED
        self.on_state_change = None
        self.ready, self.connects, self.last_error, self.probe_s = ready, connects, last_error, probe_s
        self.probes = 0
        self.sessions: list[_Session] = []

    def open_session(self, *, client, params, callbacks):
        s = _Session(self, self.connects, self.last_error)
        self.sessions.append(s)
        return s

    async def probe(self):
        self.probes += 1
        await asyncio.sleep(self.probe_s)
        return self.ready

    def status(self):
        return ServiceStatus("transcriber", ConnectionState.DEGRADED if not self.ready else self.state,
                             None, 0, None)

    def counters(self):
        return {"upstream_opens": 1}

    async def start(self):
        return None

    async def aclose(self):
        return None


async def _open(p):
    s = p.open_session(client=CLIENT, params=PARAMS, callbacks=CBS)
    await s.start()
    return s


async def test_ready_fogar_takes_the_session():
    fogar, eleven = _Provider("fogar"), _Provider("elevenlabs", warmup=2.5)
    p = FallbackSttProvider(fogar, eleven)
    s = await _open(p)
    await s.send_audio(b"x")
    assert fogar.sessions[0].audio == [b"x"] and not eleven.sessions
    assert p.counters()["stt_fallback_sessions"] == 0
    assert p.capabilities.warmup_s == 2.5


async def test_partials_follow_the_session_that_was_picked():
    """Dictation and the watchdog read it per session: a fogar session with partials off that
    falls back to ElevenLabs (which streams them) must not keep telling them it has none."""
    fogar, eleven = _Provider("fogar", partials=False), _Provider("elevenlabs")
    s = FallbackSttProvider(fogar, eleven).open_session(client=CLIENT, params=PARAMS, callbacks=CBS)
    assert s.partials is True  # nothing picked yet
    await s.start()
    assert s.partials is False  # fogar took it

    fogar, eleven = _Provider("fogar", ready=False, partials=False), _Provider("elevenlabs")
    assert (await _open(FallbackSttProvider(fogar, eleven))).partials is True


async def test_unready_fogar_falls_back_and_says_why(caplog):
    fogar, eleven = _Provider("fogar", ready=False), _Provider("elevenlabs")
    p = FallbackSttProvider(fogar, eleven)
    with caplog.at_level(logging.INFO):
        s = await _open(p)
    await s.send_audio(b"x")
    assert eleven.sessions[0].audio == [b"x"] and not fogar.sessions
    assert p.counters() == {"stt_fallback_sessions": 1, "upstream_opens": 1}
    assert "fallback[unready]" in caplog.text


async def test_failed_start_falls_back_and_closes_the_fogar_session(caplog):
    fogar = _Provider("fogar", connects=False, last_error="transcriber_handshake_failed[QUEUE_FULL]")
    eleven = _Provider("elevenlabs")
    p = FallbackSttProvider(fogar, eleven)
    with caplog.at_level(logging.INFO):
        s = await _open(p)
    assert fogar.sessions[0].closed
    assert s.state == ConnectionState.CONNECTED and eleven.sessions
    assert "fallback[transcriber_handshake_failed[QUEUE_FULL]]" in caplog.text


async def test_probe_is_cached_and_bounded(monkeypatch):
    fogar, eleven = _Provider("fogar"), _Provider("elevenlabs")
    p = FallbackSttProvider(fogar, eleven)
    await _open(p)
    await _open(p)
    assert fogar.probes == 1  # the second open reuses the probe (10 s)

    slow = _Provider("fogar", probe_s=2.0)
    p2 = FallbackSttProvider(slow, _Provider("elevenlabs"))
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    await _open(p2)
    assert loop.time() - t0 < 1.0  # 0.5 s budget
    # A slow probe is no answer: fogar's start() decides (it connected) and nothing is cached.
    assert slow.sessions and p2.counters()["stt_fallback_sessions"] == 0
    assert p2._probe is None


@pytest.mark.parametrize("fogar_ready", [True, False])
async def test_dead_fallback_keeps_the_fogar_session(fogar_ready):
    """ElevenLabs degraded for good (bad key, quota): the session stays with fogar and its
    backoff (today's behaviour) instead of a session that drops all audio."""
    fogar = _Provider("fogar", ready=fogar_ready, connects=False)
    eleven = _Provider("elevenlabs")
    eleven.state = ConnectionState.DEGRADED
    p = FallbackSttProvider(fogar, eleven)
    s = await _open(p)
    assert not eleven.sessions and fogar.sessions and not fogar.sessions[0].closed
    assert s.state == ConnectionState.RECONNECTING
    assert p.counters()["stt_fallback_sessions"] == 0


async def test_close_during_a_failed_fogar_start_opens_no_fallback():
    fogar, eleven = _Provider("fogar", ready=False, probe_s=0.1), _Provider("elevenlabs")
    p = FallbackSttProvider(fogar, eleven)
    s = p.open_session(client=CLIENT, params=PARAMS, callbacks=CBS)
    starting = asyncio.create_task(s.start())
    await asyncio.sleep(0.01)
    await s.close()
    await starting
    assert not eleven.sessions and p.counters()["stt_fallback_sessions"] == 0


async def test_state_and_status_stay_fogars():
    """D-G6: /ready and the broadcasts keep talking about fogar while sessions fall back."""
    fogar, eleven = _Provider("fogar", ready=False), _Provider("elevenlabs")
    p = FallbackSttProvider(fogar, eleven)
    hook = lambda _s: None  # noqa: E731
    p.on_state_change = hook
    assert fogar.on_state_change is hook
    assert await p.probe() is False
    assert p.status().state == ConnectionState.DEGRADED


async def test_hook_set_after_start_reaches_the_chosen_session():
    fogar, eleven = _Provider("fogar", ready=False), _Provider("elevenlabs")
    s = await _open(FallbackSttProvider(fogar, eleven))
    hook = lambda _s: None  # noqa: E731
    s.on_state_change = hook
    assert eleven.sessions[0].on_state_change is hook


async def test_close_during_start_closes_the_chosen_session():
    fogar, eleven = _Provider("fogar", probe_s=0.1), _Provider("elevenlabs")
    s = FallbackSttProvider(fogar, eleven).open_session(client=CLIENT, params=PARAMS, callbacks=CBS)
    starting = asyncio.create_task(s.start())
    await asyncio.sleep(0.01)
    await s.close()
    await starting
    assert fogar.sessions[0].closed


def _settings(**kw):
    base = dict(STT_PROVIDER="fogar", STT_FALLBACK="elevenlabs", ELEVENLABS_API_KEY=SecretStr("k"))
    return SimpleNamespace(**(base | kw))


@pytest.fixture
def builders(monkeypatch):
    monkeypatch.setitem(factory.PROVIDER_BUILDERS["stt"], "fogar", lambda s: _Provider("fogar"))
    monkeypatch.setitem(factory.PROVIDER_BUILDERS["stt"], "elevenlabs", lambda s: _Provider("elevenlabs"))


def test_factory_wraps_fogar_only_when_configured(builders):
    assert isinstance(factory.build_stt_provider(_settings()), FallbackSttProvider)
    assert factory.build_stt_provider(_settings(STT_FALLBACK="off")).name == "fogar"  # C12: as today


@pytest.mark.parametrize(
    "kw", [{"ELEVENLABS_API_KEY": None}, {"ELEVENLABS_API_KEY": SecretStr(" ")}, {"STT_PROVIDER": "elevenlabs"}]
)
def test_misconfigured_fallback_warns_and_stays_off(builders, caplog, kw):
    """C13."""
    with caplog.at_level(logging.WARNING):
        provider = factory.build_stt_provider(_settings(**kw))
    assert not isinstance(provider, FallbackSttProvider)
    assert "fallback off" in caplog.text


def test_default_is_off():
    """C15: the default config keeps today's behaviour."""
    from fogar_gateway.core.config import Settings

    assert Settings.model_fields["STT_FALLBACK"].default == "off"
