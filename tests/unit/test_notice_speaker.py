"""`services/notice_speaker.py`: qué se dice, cuándo cuenta como visto y cuándo se reintenta, con un
servicio y una sesión falsos. La sesión de verdad está en `tests/integration/test_notice_voice.py`."""

import asyncio
from types import SimpleNamespace

import pytest

from fogar_gateway.models.schemas import Client
from fogar_gateway.services import notice_speaker as ns
from fogar_gateway.services.reconnection import ConnectionState


def notice(nid: str, owner: str | None = None):
    return SimpleNamespace(id=nid, home_id="home", owner_user_id=owner, text=nid, kind="reminder")


class Service:
    def __init__(self, *notices):
        self.pending = list(notices)
        self.seen: list[tuple] = []

    async def to_speak(self, viewer, client_id):
        return list(self.pending)

    async def mark_seen(self, viewer, notice_id, *, user_id, client_id):
        self.seen.append((notice_id, viewer.owners, user_id, client_id))
        self.pending = [n for n in self.pending if n.id != notice_id]
        return True


class Session:
    claimed, closing, wants_audio, handles_notices = True, False, True, False
    client = Client(id="mac", name="mac", key_hash="h", is_active=True, user_id="ana")
    allowed_agents: list[str] | None = None

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)  # lo que dura cada aviso: True, False o None (sigue sonando)
        self.said: list[str] = []
        self.done = None

    def announce(self, text, *, on_done, still_due, muted_ok):
        self.said.append(text)
        self.done, self.still_due = on_done, still_due
        outcome = self.outcomes.pop(0) if self.outcomes else True
        if outcome is not None:
            asyncio.get_running_loop().call_soon(on_done, outcome)
        return True


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(ns, "RETRY_S", 0.01)
    monkeypatch.setattr(ns, "spoken_text", lambda n: n.text)


def speaker(service, sessions, tts_name="fake"):
    tts = SimpleNamespace(name=tts_name, state=ConnectionState.CONNECTED)
    return ns.NoticeSpeaker(service, lambda: tts, lambda client_id: sessions)


async def finished(s):
    async with asyncio.timeout(5):
        while s._live:
            await asyncio.sleep(0.005)


async def test_says_them_one_by_one_and_each_counts_as_seen():
    service, session = Service(notice("a", "ana"), notice("b")), Session(None)
    s = speaker(service, [session])
    s.poke("mac")
    s.poke("mac")  # a la vez: no lo dice dos veces
    await asyncio.sleep(0.05)
    assert session.said == ["a"] and service.seen == []  # suena: aún no está visto ni sale el otro
    session.done(True)
    await finished(s)
    assert session.said == ["a", "b"]
    assert service.seen == [
        (nid, frozenset({None, "ana"}), "ana", "mac") for nid in ("a", "b")]


async def test_what_did_not_sound_is_retried_and_not_seen_until_it_does():
    service, session = Service(notice("a")), Session(False, False, True)
    s = speaker(service, [session])
    s.poke("tv")
    await finished(s)
    assert session.said == ["a"] * 3 and len(service.seen) == 1


async def test_one_that_cannot_be_said_does_not_hide_the_rest():
    service = Service(notice("🎂"), notice("pasta"))
    session = Session(False, True, False, False)
    s = speaker(service, [session])
    s.poke("tv")
    await asyncio.sleep(0.2)
    assert session.said[:3] == ["🎂", "pasta", "🎂"]
    assert service.seen[0][0] == "pasta"
    await s.aclose()


async def test_without_a_session_nothing_is_said_until_it_comes_back():
    service, sessions = Service(notice("a")), []
    s = speaker(service, sessions)
    s.poke("tv")
    assert not s._live
    for silent in ("closing", "claimed", "wants_audio", "handles_notices"):
        bad = Session()
        setattr(bad, silent, silent in ("closing", "handles_notices"))
        sessions[:] = [bad]
        s.poke("tv")
        assert not s._live and bad.said == []
    # Se va a mitad: la tarea termina y al volver se dice en la sesión nueva.
    first = Session(None)
    sessions[:] = [first]
    s.poke("tv")
    await asyncio.sleep(0.02)
    first.closing = True
    first.done(False)
    await finished(s)
    assert service.seen == []
    sessions[:] = [first, second := Session()]
    s.poke("tv")
    await finished(s)
    assert second.said == ["a"] and len(service.seen) == 1


async def test_coming_back_while_the_old_session_dies_retries_at_once(monkeypatch):
    monkeypatch.setattr(ns, "RETRY_S", 60)
    service, old, new = Service(notice("a")), Session(None), Session()
    sessions = [old]
    s = speaker(service, sessions)
    s.poke("tv")
    await asyncio.sleep(0.02)
    sessions.append(new)
    s.poke("tv")  # la vieja aún no se sabe muerta
    old.closing = True
    old.done(False)
    await finished(s)
    assert new.said == ["a"] and len(service.seen) == 1


async def test_an_agent_taken_away_with_the_session_open_counts_at_once():
    service, session = Service(notice("a")), Session(None)
    asked = []

    async def to_speak(viewer, client_id):
        asked.append(viewer.agents)
        return list(service.pending)

    service.to_speak = to_speak
    s = speaker(service, [session])
    s.poke("tv")
    await asyncio.sleep(0.02)
    session.allowed_agents = ["main"]
    assert await session.still_due() and asked == [None, frozenset({"main"})]
    await s.aclose()


async def test_with_the_voice_off_nothing_is_shown_and_closing_stops_it():
    service, session = Service(notice("a")), Session()
    s = speaker(service, [session], tts_name="off")
    s.poke("tv")
    await asyncio.sleep(0.05)
    assert s._live and session.said == [] and service.seen == []
    await s.aclose()
    assert not s._live


async def test_a_failing_read_is_retried():
    service, session = Service(notice("a")), Session()
    real, fails = service.to_speak, [RuntimeError("x")]

    async def flaky(viewer, client_id):
        if fails:
            raise fails.pop()
        return await real(viewer, client_id)

    service.to_speak = flaky
    s = speaker(service, [session])
    s.poke("tv")
    await finished(s)
    assert session.said == ["a"] and len(service.seen) == 1
