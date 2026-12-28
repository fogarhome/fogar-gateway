# ruff: noqa: F401, F811
"""Un `/say` que suena por `/events` (`DeviceEvents.announce`) gasta el tope de síntesis
del aparato que lo dice (`MAX_STREAMS_PER_CLIENT`) y no se lo salta; y al retirar el
aparato (`close_device`, lo que hace `close_client_sessions`) no queda ningún aviso suyo sonando."""

import asyncio
import json

from fogar_gateway.core.config import settings
from fogar_gateway.models.schemas import ClientConfig
from fogar_gateway.services import events as ev
from fogar_gateway.services.speech.elevenlabs import tts as tts_mod
from fogar_gateway.services.speech.elevenlabs.tts import ElevenLabsTtsProvider
from tests.unit.test_elevenlabs_tts import VOICE, _restore_consts, fake, make_settings
from tests.unit.test_events import _client, _kinds, hub


async def _until_turn_ends(device, n=1):
    for _ in range(300):
        if [k[0] for k in _kinds(device)].count("turn_end") >= n:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(_kinds(device))


async def test_an_announcement_by_events_spends_the_device_tts_cap(hub, fake, monkeypatch):
    monkeypatch.setattr(settings, "AUDIO_PACING_ENABLED", False)
    p = ElevenLabsTtsProvider(make_settings(fake.url))
    held = [await p.connect(VOICE, 1.0, "tele") for _ in range(tts_mod.MAX_STREAMS_PER_CLIENT)]
    try:
        assert all(s is not None for s in held)
        tele = ev.EventHub(hub).open(_client("tele"), ClientConfig(), audio=True)
        listener = tele.listen()
        before = p.counters().get("capacity_refusals", 0)
        assert tele.announce("la cena está lista", p)
        await _until_turn_ends(tele)
        # Rechazada por el tope de ese aparato: el aviso va solo en texto, sin audio.
        assert p.counters().get("capacity_refusals", 0) == before + 1
        live = []
        while not listener.queue.empty():
            item = listener.queue.get_nowait()
            if item is not None:
                live.append(json.loads(item[1].split("data: ", 1)[1])["type"])
        assert "token" in live and "audio" not in live, live
        # Otro aparato sigue teniendo voz.
        other = await p.connect(VOICE, 1.0, "altavoz")
        assert other is not None
        await other.close()
    finally:
        await asyncio.gather(*(s.close() for s in held if s is not None))


class _SlowStream:
    def __init__(self):
        self.closed = False

    async def send_text_chunk(self, text):
        pass

    async def end(self):
        pass

    async def get_audio_stream(self):
        await asyncio.sleep(3600)
        yield b""

    async def close(self):
        self.closed = True


class _SlowTts:
    name = "fake"

    def __init__(self):
        self.calls: list[str] = []
        self.streams: list[_SlowStream] = []

    def resolve_voice(self, configured):
        return configured

    async def connect(self, voice, speed, client_id):
        self.calls.append(client_id)
        s = _SlowStream()
        self.streams.append(s)
        return s


async def test_announcements_by_events_go_one_at_a_time_and_stop_when_the_device_is_retired(hub):
    events = ev.EventHub(hub)
    tele = events.open(_client("tele"), ClientConfig(), audio=True)
    tele.listen()
    tts = _SlowTts()
    assert [tele.announce(f"aviso {n}", tts) for n in range(3)] == [True, True, True]
    for _ in range(100):
        if tts.calls:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert tts.calls == ["tele"], "más de una síntesis de aviso a la vez, o con otro aparato"
    events.close_device("tele")  # retirado o desactivado
    await asyncio.sleep(0.1)
    assert events.device("tele") is None and not tele.speaks_announcements
    assert tts.calls == ["tele"], "tras retirar el aparato se abrió otra síntesis de aviso"
    assert all(s.closed for s in tts.streams)
    assert tele._announcements == 0
