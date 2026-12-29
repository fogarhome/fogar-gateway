"""Conversaciones (M19): reglas del día, la tabla, la importación de antes de M19, el índice
y el reparto del push (`ClientRegistry`). services/conversations.py."""

import asyncio
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine

from fogar_gateway.api.deps import open_conversation
from fogar_gateway.core.config import settings
from fogar_gateway.db.models import DEFAULT_HOME_ID, ClientRecord, ConversationRecord, HomeRecord
from fogar_gateway.services import conversations as conv_mod
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.authz import ACTIONS, Actor
from fogar_gateway.services.channel import ChannelHub
from fogar_gateway.services.conversations import (
    Conversation,
    ConversationClientMissing,
    ConversationIndex,
    ConversationService,
    SessionConversation,
    TitleCache,
    conversation_day,
    history_messages,
    session_key_for,
    session_title,
)
from fogar_gateway.services.openclaw.registry import ClientRegistry
from fogar_gateway.services.scopes import ALL_SCOPES


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'gateway.db'}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        for cid in ("tv", "web"):
            s.add(ClientRecord(id=cid, name=cid.upper(), key_hash=hash_key(f"key-{cid}")))
        s.commit()
    return engine


@pytest.fixture
def service(engine):
    return ConversationService(engine)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = Clock(datetime(2026, 11, 14, 12, 0))
    monkeypatch.setattr(conv_mod, "_now", c)
    return c


# ── El día ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "now, day",
    [
        (datetime(2026, 11, 14, 4, 59), date(2026, 11, 13)),  # antes del corte: aún es ayer
        (datetime(2026, 11, 14, 5, 0), date(2026, 11, 14)),
        (datetime(2026, 11, 14, 23, 59), date(2026, 11, 14)),
        (datetime(2026, 11, 15, 0, 30), date(2026, 11, 14)),
    ],
)
def test_the_day_starts_at_the_configured_hour(now, day):
    assert settings.CONVERSATION_DAY_START_HOUR == 5
    assert conversation_day(now) == day


def test_day_start_hour_zero_is_midnight(monkeypatch):
    monkeypatch.setattr(settings, "CONVERSATION_DAY_START_HOUR", 0)
    assert conversation_day(datetime(2026, 11, 14, 0, 1)) == date(2026, 11, 14)


def test_day_start_hour_is_validated():
    from pydantic import ValidationError

    from fogar_gateway.core.config import Settings

    with pytest.raises(ValidationError):
        Settings(CONVERSATION_DAY_START_HOUR=24)  # type: ignore[call-arg]


def test_session_key_of_a_conversation():
    assert session_key_for("main", "abc") == "agent:main:fogar-abc"


# ── La tabla ─────────────────────────────────────────────────────────────


async def test_default_conversation_is_one_per_client_agent_and_day(service, clock):
    first = await service.default_for("tv", "main")
    assert first.kind == "default"
    assert first.day == date(2026, 11, 14)
    assert first.session_key == f"agent:main:fogar-{first.id}"
    assert await service.default_for("tv", "main") == first
    assert (await service.default_for("tv", "other")).id != first.id  # otro agente
    assert (await service.default_for("web", "main")).id != first.id  # otro cliente
    clock.now = datetime(2026, 11, 15, 5, 0)  # tras el corte del día siguiente
    tomorrow = await service.default_for("tv", "main")
    assert tomorrow.id != first.id and tomorrow.day == date(2026, 11, 15)


async def test_a_race_on_the_default_conversation_returns_the_same_row(service, engine):
    """El índice único (cliente, agente, día) resuelve dos altas a la vez."""
    day = date(2026, 11, 14)
    first = service._default_for("tv", "main", day)
    real = ConversationService._find_default(Session(engine), "tv", "main", day)
    # Como si la otra sesión no la hubiera visto al buscar: el alta choca y devuelve la suya.
    service._find_default = MagicMock(side_effect=[None, real])
    assert service._default_for("tv", "main", day).id == first.id


async def test_created_conversations_are_always_new(service):
    a, b = await service.create("web", "main"), await service.create("web", "main")
    assert a.id != b.id and a.kind == b.kind == "created" and a.day is None


async def test_a_home_conversation_opens_from_any_home_device(service, monkeypatch):
    """M20: la del hogar se abre desde cualquier dispositivo del hogar (antes, solo desde el suyo).
    Lo privado: tests/unit/test_conversation_visibility.py."""
    monkeypatch.setattr("fogar_gateway.api.deps.audit", AsyncMock())
    web = await service.create("web", "main")
    device = Actor("unknown", "member", "home", None, "other-tv", ALL_SCOPES, "http", "t")
    read = ACTIONS["conversations.read"]
    assert (await open_conversation(service, device, read, web.id)) == web
    with pytest.raises(HTTPException):
        await open_conversation(service, device, read, "does-not-exist")


async def test_note_turn_counts_and_stamps(service, engine):
    conv = await service.create("web", "main")
    await service.note_turn(conv.id)
    await service.note_turn(conv.id)
    (row,) = await service.list_rows("web")
    assert row.record.turn_count == 2
    assert row.record.last_turn_at is not None
    assert row.client_name == "WEB"


async def test_the_index_knows_the_last_activity(service, engine, monkeypatch):
    """#480: `active_at` (último turno o creación) está al día en el índice sin leer la BD;
    un turno avisa al índice solo si cambia el día de la actividad."""

    class _Midday(datetime):  # `note_turn` usa `datetime.now(UTC)`: sin cruzar la medianoche
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 3, 12, 0, tzinfo=tz)

    monkeypatch.setattr(conv_mod, "datetime", _Midday)
    conv = await service.create("web", "main")
    assert conv.active_at is not None and conv.active_at.tzinfo is not None
    fired: list[int] = []
    service.index.on_change = lambda: fired.append(1)
    old = datetime(2026, 1, 1, tzinfo=UTC)
    service.index.touch(conv.id, old)
    assert service.index.get(conv.session_key).active_at == old
    assert fired == [1]
    await service.note_turn(conv.id)
    first = service.index.get(conv.session_key).active_at
    assert first > old and fired == [1, 1]
    await service.note_turn(conv.id)  # el mismo día: sin aviso
    assert service.index.get(conv.session_key).active_at >= first and fired == [1, 1]
    service.index.touch("does-not-exist", old)  # no está en el índice: nada
    assert fired == [1, 1]
    fresh = ConversationService(engine)
    await fresh.load()
    loaded = fresh.index.get(conv.session_key)
    assert loaded == conv  # `active_at` no cuenta para la igualdad
    (row,) = await service.list_rows("web")
    assert loaded.active_at == row.record.last_turn_at.replace(tzinfo=UTC)


async def test_a_default_conversation_nobody_spoke_in_has_no_activity(service):
    """#480: la del día que crea el handshake no cuenta como actividad (si no desplazaría a las
    reales del top de audiencias); la primera palabra la mete en el índice y avisa."""
    conv = await service.default_for("web", "main")
    assert conv.active_at is None
    assert service.index.get(conv.session_key).active_at is None
    fired: list[int] = []
    service.index.on_change = lambda: fired.append(1)
    await service.note_turn(conv.id)
    assert service.index.get(conv.session_key).active_at is not None and fired == [1]
    fresh = ConversationService(service._engine)
    await fresh.load()
    assert fresh.index.get(conv.session_key).active_at is not None  # ya tiene `last_turn_at`


async def test_list_puts_the_last_spoken_first(service):
    old, new = await service.create("web", "main"), await service.create("tv", "main")
    await service.note_turn(old.id)
    rows = await service.list_rows()
    assert [r.record.id for r in rows] == [old.id, new.id]
    assert [r.record.id for r in await service.list_rows("tv")] == [new.id]


async def test_load_fills_the_index(service, engine):
    conv = await service.create("web", "main")
    fresh = ConversationService(engine)
    assert fresh.index.get(conv.session_key) is None
    await fresh.load()
    assert fresh.index.get(conv.session_key) == conv


async def test_rows_saved_with_an_uppercase_agent_are_read_in_lowercase(service, engine, clock):
    """Auditoría 3.0 ronda 2, B-r2-1/C-r2-1: filas de antes de C-1 con el agente en mayúsculas.
    OpenClaw guarda la clave en minúsculas: el gateway las lee así y no duplica la del día."""
    record = ConversationRecord(client_id="tv", agent="Main", kind="default", day=conversation_day(), session_key="")
    record.session_key = f"agent:Main:fogar-{record.id}"
    with Session(engine, expire_on_commit=False) as s:
        s.add(record)
        s.commit()
    lower_key = f"agent:main:fogar-{record.id}"

    conv = await service.default_for("tv", "main")
    assert (conv.id, conv.agent, conv.session_key) == (record.id, "main", lower_key)
    assert (await service.get(record.id)).session_key == lower_key
    fresh = ConversationService(engine)
    await fresh.load()
    assert fresh.index.get(lower_key).id == record.id


def test_with_both_main_and_Main_the_default_is_the_one_with_history(service, engine):
    """Revisión de B-r2-1: el índice único distingue mayúsculas; se elige siempre la usada."""
    day = date(2026, 11, 14)
    with Session(engine, expire_on_commit=False) as s:
        rows = [
            ConversationRecord(client_id="tv", agent=a, kind="default", day=day, session_key=f"k-{a}", turn_count=n)
            for a, n in (("main", 0), ("Main", 3))
        ]
        s.add_all(rows)
        s.commit()
    for _ in range(3):
        assert service._default_for("tv", "main", day).id == rows[1].id


async def test_a_client_with_conversations_cannot_be_deleted(service, engine):
    """PRAGMA foreign_keys=ON en cada conexión (db/database.py): la conversación guarda siempre
    su dispositivo (M20), así que un dispositivo con conversaciones se retira, no se borra."""
    conv = await service.create("web", "main")
    with pytest.raises(IntegrityError), Session(engine) as s:
        s.delete(s.get(ClientRecord, "web"))
        s.commit()
    assert (await service.get(conv.id)) is not None


async def test_a_conversation_for_a_missing_client_fails_cleanly(service, clock):
    """La clave foránea rechaza el alta (p. ej. el cliente se borró a la vez)."""
    with pytest.raises(ConversationClientMissing):
        await service.default_for("borrado", "main")
    with pytest.raises(ConversationClientMissing):
        await service.create("borrado", "main")
    assert service.index.get("agent:main:fogar-x") is None


async def test_list_hides_default_conversations_nobody_spoke_in(service, clock):
    silent = await service.default_for("tv", "main")
    spoken = await service.default_for("web", "main")
    created = await service.create("tv", "main")  # una elegida sí sale, aunque esté vacía
    await service.note_turn(spoken.id)
    assert {r.record.id for r in await service.list_rows()} == {spoken.id, created.id}
    assert (await service.row(silent.id)) is not None  # por id, sí


async def test_titles_are_cached_and_failures_are_not():
    reads = []

    class OpenClaw:
        fail = False

        async def request(self, method, params, timeout=10.0):
            reads.append(method)
            if OpenClaw.fail:
                raise RuntimeError("down")
            return {"sessions": [{"key": "k", "derivedTitle": "Cena"}], "hasMore": False}

    cache = TitleCache()
    assert await cache.get(OpenClaw()) == {"k": "Cena"}
    assert await cache.get(OpenClaw()) == {"k": "Cena"}
    assert reads == ["sessions.list"]  # la segunda, de la caché
    cache._at = None  # caducada
    OpenClaw.fail = True
    assert await cache.get(OpenClaw()) == {}
    assert await cache.get(OpenClaw()) == {}
    assert len(reads) == 2  # un fallo se recuerda un rato: la segunda no pregunta
    cache._failed_at -= 60  # pasado TITLES_FAILURE_TTL_S
    assert await cache.get(OpenClaw()) == {}
    assert len(reads) == 3


async def test_concurrent_title_requests_share_one_read():
    started, release = asyncio.Event(), asyncio.Event()
    reads = []

    class Hanging:
        async def request(self, method, params, timeout=10.0):
            reads.append(method)
            started.set()
            await release.wait()
            raise TimeoutError()

    cache = TitleCache()
    waiters = [asyncio.create_task(cache.get(Hanging())) for _ in range(5)]
    await started.wait()
    waiters[0].cancel()  # una petición que se va no cancela la lectura de las demás
    release.set()
    results = await asyncio.gather(*waiters[1:])
    assert results == [{}] * 4 and reads == ["sessions.list"]
    assert await cache.get(Hanging()) == {} and reads == ["sessions.list"]  # fallo recordado


class _SlowOpenClaw:
    """`sessions.list` se queda esperando a `release`; cada lectura devuelve las filas de su inicio."""

    def __init__(self, *rows) -> None:
        self.rows = list(rows)
        self.reads = 0
        self.fail = False
        self.release = asyncio.Event()

    async def request(self, method, params, timeout=10.0):
        self.reads += 1
        rows = list(self.rows)
        await self.release.wait()
        if self.fail:
            raise RuntimeError("down")
        return {"sessions": rows, "hasMore": False}


async def _warm(*rows) -> tuple[TitleCache, _SlowOpenClaw]:
    cache, openclaw = TitleCache(), _SlowOpenClaw(*rows)
    openclaw.release.set()
    await cache.get(openclaw)
    openclaw.release.clear()
    return cache, openclaw


async def test_known_never_waits_and_refreshes_behind():
    cache, openclaw = await _warm({"key": "k", "derivedTitle": "Cena", "category": "Casa"})
    assert cache.known(openclaw, "k") == ("Cena", "Casa")
    await asyncio.sleep(0)
    assert openclaw.reads == 1  # vigente: no se lee
    cache._at -= 60  # caducada
    openclaw.rows = [{"key": "k", "derivedTitle": "Comida", "category": "Casa"}]
    assert cache.known(openclaw, "k") == cache.known(openclaw, "k") == ("Cena", "Casa")
    assert await asyncio.wait_for(cache.get(openclaw), 1) == {"k": "Cena"}  # la lista tampoco espera
    await asyncio.sleep(0)
    openclaw.release.set()
    await cache._fetch
    assert openclaw.reads == 2
    assert cache.known(openclaw, "k") == ("Comida", "Casa")


async def test_expired_titles_answer_at_once_and_refresh_behind():
    """Only the TTL ran out: the list gets the last read now and one refresh starts behind."""
    cache, openclaw = await _warm({"key": "k", "derivedTitle": "Cena", "category": "Casa"})
    cache._at -= 60
    openclaw.rows = [{"key": "k", "derivedTitle": "Comida", "category": "Voz"}]
    assert await asyncio.wait_for(cache.get(openclaw), 1) == {"k": "Cena"}
    assert cache.groups == {"k": "Casa"}
    await asyncio.sleep(0)
    assert openclaw.reads == 2
    openclaw.release.set()
    await cache._fetch
    assert await cache.get(openclaw) == {"k": "Comida"} and cache.groups == {"k": "Voz"}
    assert openclaw.reads == 2  # vigente otra vez


async def test_concurrent_lists_with_expired_titles_share_one_refresh():
    cache, openclaw = await _warm({"key": "k", "derivedTitle": "Cena"})
    cache._at -= 60
    lists = await asyncio.wait_for(asyncio.gather(*(cache.get(openclaw) for _ in range(5))), 1)
    assert lists == [{"k": "Cena"}] * 5
    await asyncio.sleep(0)
    assert openclaw.reads == 2 and len(cache._reads) == 1
    openclaw.release.set()
    await cache.aclose()


async def test_a_failed_refresh_keeps_the_expired_titles_and_is_remembered():
    cache, openclaw = await _warm({"key": "k", "derivedTitle": "Cena", "category": "Casa"})
    cache._at -= 60
    openclaw.fail = True
    openclaw.release.set()
    assert await cache.get(openclaw) == {"k": "Cena"}
    await cache._fetch
    assert cache.failed
    assert await cache.get(openclaw) == {"k": "Cena"} and cache.groups == {"k": "Casa"}
    await asyncio.sleep(0)
    assert openclaw.reads == 2  # TITLES_FAILURE_TTL_S: no new read yet
    cache._failed_at -= 60
    openclaw.fail = False
    assert await cache.get(openclaw) == {"k": "Cena"}
    await cache._fetch
    assert openclaw.reads == 3 and not cache.failed


async def test_after_a_short_drop_the_first_list_reads_again():
    """The refresh in flight failed on the drop (<TITLES_FAILURE_TTL_S ago): after the reconnect
    the list neither answers empty nor the old read, it waits for a fresh one."""
    cache, openclaw = await _warm({"key": "k", "derivedTitle": "Cena", "category": "Casa"})
    cache._at -= 60
    openclaw.fail = True
    openclaw.release.set()
    assert await cache.get(openclaw) == {"k": "Cena"}
    await cache._fetch
    assert cache.failed
    openclaw.fail = False
    openclaw.rows = [{"key": "k", "derivedTitle": "Cena", "category": "Hogar"}]
    cache.reconnected()
    assert await cache.get(openclaw) == {"k": "Cena"} and cache.groups == {"k": "Hogar"}
    assert openclaw.reads == 3 and not cache.failed


async def test_a_refresh_behind_that_began_before_forget_is_not_served_after_it():
    """`conversation_groups` lands while an expired list's refresh is still reading the old
    state: the client's re-read waits for a new read and never gets the old one."""
    cache, openclaw = await _warm({"key": "k", "derivedTitle": "Cena", "category": "Casa"})
    cache._at -= 60
    assert await cache.get(openclaw) == {"k": "Cena"}
    await asyncio.sleep(0)
    [stale] = cache._reads  # began with the old rows
    openclaw.rows = [{"key": "k", "derivedTitle": "Cena", "category": "Hogar"}]
    cache.forget()
    reread = asyncio.create_task(cache.get(openclaw))
    await asyncio.sleep(0.01)
    assert not reread.done()
    openclaw.release.set()
    await stale
    assert await reread == {"k": "Cena"} and cache.groups == {"k": "Hogar"}
    assert openclaw.reads == 3


@pytest.mark.parametrize("change", [
    lambda c: c.forget(),
    lambda c: c.title_set("k", "Comida"),
    lambda c: c.group_set("k", "Voz"),
])
async def test_after_forget_the_list_still_waits_for_a_fresh_read(change):
    """`conversation_groups` tells clients to re-read the list: it must not be the old one."""
    cache, openclaw = await _warm({"key": "k", "derivedTitle": "Cena", "category": "Casa"})
    change(cache)
    openclaw.rows = [{"key": "k", "derivedTitle": "Cena", "category": "Hogar"}]
    listing = asyncio.create_task(cache.get(openclaw))
    await asyncio.sleep(0.01)
    assert not listing.done()
    openclaw.release.set()
    assert await listing == {"k": "Cena"} and cache.groups == {"k": "Hogar"}
    assert openclaw.reads == 2


async def test_known_without_any_read_yet_is_unknown_and_starts_one():
    cache, openclaw = TitleCache(), _SlowOpenClaw({"key": "k", "derivedTitle": "Cena"})
    openclaw.release.set()
    assert cache.known(openclaw, "k") == (None, None)
    await cache.get(openclaw)
    assert cache.known(openclaw, "k") == ("Cena", None) and openclaw.reads == 1


async def test_known_keeps_the_last_read_when_the_refresh_fails():
    cache, openclaw = await _warm({"key": "k", "derivedTitle": "Cena", "category": "Casa"})
    cache._at, openclaw.fail = None, True
    openclaw.release.set()
    assert await cache.get(openclaw) == {}
    assert cache.known(openclaw, "k") == ("Cena", "Casa")
    await asyncio.sleep(0)
    assert openclaw.reads == 2  # el fallo se recuerda: abrir otra no vuelve a preguntar


@pytest.mark.parametrize(("change", "expected"), [
    (lambda c: c.group_set("k", "Voz"), ("Cena", "Voz")),
    (lambda c: c.group_set("k", None), ("Cena", None)),
    (lambda c: c.group_renamed("Casa", "Hogar"), ("Cena", "Hogar")),
    (lambda c: c.group_renamed("Casa", None), ("Cena", None)),
    (lambda c: c.group_renamed("Otro", "Hogar"), ("Cena", "Casa")),
    (lambda c: c.title_set("k", "Comida"), ("Comida", "Casa")),
])
async def test_known_shows_a_change_of_the_gateway_at_once(change, expected):
    """Ni el valor viejo de la caché ni el de una lectura que empezó antes del cambio."""
    cache, openclaw = await _warm({"key": "k", "derivedTitle": "Cena", "category": "Casa"})
    cache._at -= 60
    cache.known(openclaw, "k")
    await asyncio.sleep(0)
    [stale] = cache._reads
    change(cache)
    openclaw.release.set()
    await stale
    openclaw.release.clear()
    assert cache.known(openclaw, "k") == expected
    assert cache._fetch is not stale  # y la siguiente lectura es nueva
    await cache.aclose()


async def test_aclose_cancels_every_read_also_one_that_forget_dropped():
    cache, openclaw = TitleCache(), _SlowOpenClaw()
    cache.known(openclaw, "k")
    cache.forget()
    cache.known(openclaw, "k")
    await asyncio.sleep(0)
    reads = list(cache._reads)
    assert len(reads) == 2
    await cache.aclose()
    assert all(r.cancelled() for r in reads)
    await asyncio.sleep(0)
    assert not cache._reads


# ── sessions.list, paginado ──────────────────────────────────────────────


class FakeOpenClaw:
    def __init__(self, rows, page=None):
        self.rows = rows
        self.page = page
        self.calls = []

    async def request(self, method, params, timeout=10.0):
        self.calls.append((method, params))
        offset, limit = params.get("offset", 0), self.page or params["limit"]
        page = self.rows[offset:offset + limit]
        more = offset + limit < len(self.rows)
        return {"sessions": page, "hasMore": more, "nextOffset": offset + limit if more else None}


async def test_openclaw_sessions_are_listed_page_by_page_with_titles():
    rows = [{"key": f"agent:main:fogar-{i}"} for i in range(5)] + [{"nokey": 1}]
    openclaw = FakeOpenClaw(rows, page=2)
    listed = await conv_mod.list_openclaw_sessions(openclaw)
    assert [r["key"] for r in listed] == [f"agent:main:fogar-{i}" for i in range(5)]
    assert len(openclaw.calls) == 3
    assert all(p["archived"] == "all" and p["includeDerivedTitles"] for _, p in openclaw.calls)


# ── Lectura de OpenClaw ───────────────────────────────────────────────────


def test_history_is_normalised_to_role_text_and_time():
    raw = [
        {"role": "user", "content": "hola", "timestamp": 1_794_665_071_190,
         "__openclaw": {"id": "m-1", "seq": 1}},
        {"role": "assistant", "content": [{"type": "text", "text": "¿qué tal?"},
                                          {"type": "toolCall", "name": "x"}], "timestamp": 1},
        {"role": "assistant", "content": [{"type": "toolCall", "name": "x"}]},  # sin texto
        {"role": "toolResult", "content": "secret"},
        {"role": "custom", "customType": "run-failed-before-reply", "content": "fallo"},
        "basura",
    ]
    assert history_messages(raw) == [
        {"id": "m-1", "role": "user", "text": "hola",
         "timestamp": datetime.fromtimestamp(1_794_665_071.19, UTC)},
        {"id": None, "role": "assistant", "text": "¿qué tal?",
         "timestamp": datetime.fromtimestamp(0.001, UTC),
         # after its text: `at` = its length (9); the one of the row without text is dropped
         "steps": [{"name": "x", "state": "done", "detail": None, "input": None, "output": None, "at": 9}]},
    ]
    assert history_messages(None) == []


def test_history_steps_belong_to_the_reply_that_follows_them():
    raw = [
        {"role": "user", "content": "busca"},
        {"role": "assistant", "content": [{"type": "toolCall", "id": "a", "name": "web_search",
                                           "arguments": {"q": "SECRET"}},
                                          {"type": "toolCall", "id": "b", "name": "rm -rf /"}]},
        {"role": "toolResult", "toolCallId": "b", "toolName": "rm -rf /", "isError": True,
         "content": [{"type": "text", "text": "SECRET"}]},
        {"role": "toolResult", "toolCallId": "a", "isError": False},
        {"role": "assistant", "content": [{"type": "toolCall", "id": "c", "name": "hidden"}],
         "display": False},
        {"role": "assistant", "content": [{"type": "text", "text": "hecho"}]},
        {"role": "user", "content": "otra"},
        {"role": "assistant", "content": [{"type": "toolCall", "id": "d", "name": "exec"}]},
        {"role": "user", "content": "y otra"},  # a turn with no reply: its steps are dropped
        {"role": "assistant", "content": [{"type": "text", "text": "sin pasos"}]},
    ]
    replies = [m for m in history_messages(raw) if m["role"] == "assistant"]
    assert [m["steps"] for m in replies] == [
        # 5.10: before the text (`at` 0), with what the call did, as live
        [{"name": "web_search", "state": "done", "detail": "SECRET", "input": '{\n  "q": "SECRET"\n}',
          "output": None, "at": 0},
         {"name": None, "state": "failed", "detail": None, "input": None, "output": "SECRET", "at": 0}],
        [],
    ]


def test_history_steps_keep_their_place_in_the_text():
    """5.10: `at` is where the step happened in its reply's text, in UTF-16 units (the web's
    `String.length`), past the leading spaces the text loses; JSON arguments in a string are read."""
    raw = [
        {"role": "assistant", "content": [
            {"type": "text", "text": "  Miro 🔎. "},
            {"type": "toolCall", "id": "a", "name": "exec", "arguments": '{"command": "ls"}'},
            {"type": "text", "text": "Hecho."},
            {"type": "toolCall", "id": "b", "name": "read", "arguments": "no es json"},
        ]},
        {"role": "toolResult", "toolCallId": "a", "content": "a.md\nb.md"},
    ]
    [reply] = history_messages(raw)
    assert reply["text"] == "Miro 🔎. Hecho."
    first, second = reply["steps"]
    assert reply["text"].encode("utf-16-le")[: first["at"] * 2].decode("utf-16-le") == "Miro 🔎. "
    assert (first["detail"], first["input"], first["output"]) == ("ls", "ls", "a.md\nb.md")
    assert second["at"] == len(reply["text"]) + 1  # the emoji is two UTF-16 units
    assert (second["input"], second["output"]) == ("no es json", None)


def test_history_reads_claude_cli_steps_in_one_row():
    """#538: the `claude-cli` runtime (green-house, OpenClaw 2026.12.17) sends `toolcall` (lower
    case) and the `tool_result` of the same call as parts of ONE assistant row, with `tool_use_id`
    and `is_error`; the result content has no text blocks. Anonymised shape of a real reply."""
    raw = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "stopReason": "toolUse",
         "content": [{"type": "thinking", "thinking": "", "signature": "s"}]},
        {"role": "assistant", "stopReason": "toolUse", "content": [
            {"type": "toolcall", "id": "toolu_a", "name": "ToolSearch",
             "arguments": {"query": "select:x"}, "caller": {"type": "direct"}},
            {"type": "tool_result", "tool_use_id": "toolu_a", "name": "ToolSearch",
             "is_error": False, "content": [{"type": "tool_reference", "tool_name": "x"}]}]},
        {"role": "assistant", "stopReason": "toolUse", "content": [
            {"type": "toolcall", "id": "toolu_b", "name": "exec", "arguments": {"command": "ls"}},
            {"type": "tool_result", "tool_use_id": "toolu_b", "name": "exec", "is_error": True,
             "content": [{"type": "text", "text": "boom"}]}]},
        {"role": "assistant", "stopReason": "stop", "content": [{"type": "text", "text": "done"}]},
    ]
    [_, reply] = history_messages(raw)
    first, second = reply["steps"]
    assert (first["name"], first["state"], first["output"], first["at"]) == ("ToolSearch", "done", None, 0)
    assert (second["name"], second["state"], second["detail"], second["output"]) == ("exec", "failed", "ls", "boom")


@pytest.mark.parametrize("call_type", ["toolcall", "toolCall", "TOOL_CALL", "tool_use", "toolUse"])
@pytest.mark.parametrize("id_field", ["tool_call_id", "toolCallId", "tool_use_id", "toolUseId", "id"])
@pytest.mark.parametrize("error_field", ["isError", "is_error"])
def test_history_pairs_results_whatever_the_spelling(call_type, id_field, error_field):
    """OpenClaw compares tool types lower-cased and reads the id (of the call and of its result) and
    the error flag from several fields; a `toolResult` row and an inline `tool_result` part both
    close their step."""
    call = {"type": call_type, id_field: "c1", "name": "exec"}
    row_result = {"role": "toolResult", id_field: "c1", error_field: True,
                  "content": [{"type": "text", "text": "row"}]}
    part_result = {"type": "tool_result", id_field: "c1", error_field: True,
                   "content": [{"type": "text", "text": "part"}]}
    done = {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}
    by_row = history_messages([{"role": "assistant", "content": [call]}, row_result, done])
    by_part = history_messages([{"role": "assistant", "content": [call, part_result]}, done])
    assert [(s["state"], s["output"]) for s in by_row[0]["steps"]] == [("failed", "row")]
    assert [(s["state"], s["output"]) for s in by_part[0]["steps"]] == [("failed", "part")]


def test_history_result_with_its_own_id_pairs_by_its_call_id():
    """A result part can carry an `id` of its own next to the id of its call: the call id wins."""
    raw = [
        {"role": "assistant", "content": [
            {"type": "toolcall", "id": "call-1", "name": "exec"},
            {"type": "tool_result", "id": "result-1", "tool_use_id": "call-1", "is_error": True,
             "content": [{"type": "text", "text": "boom"}]}]},
        {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
    ]
    [reply] = history_messages(raw)
    assert [(s["state"], s["output"]) for s in reply["steps"]] == [("failed", "boom")]


def test_title_prefers_the_derived_one():
    assert session_title({"derivedTitle": " Luces ", "displayName": "x"}) == "Luces"
    assert session_title({"displayName": "Cena", "label": "y"}) == "Cena"
    assert session_title({"label": "z"}) == "z"
    assert session_title({"derivedTitle": "  ", "key": "k"}) is None


# ── Cambio de día de una sesión ───────────────────────────────────────────


async def test_a_default_session_moves_to_the_new_day(service, clock):
    first = await service.default_for("tv", "main")
    session = SessionConversation(first, explicit=False, service=service)
    moves = []

    async def on_move(old, new):
        moves.append((old.id, new.id))

    session.on_move = on_move
    await session.refresh()
    assert session.current == first and moves == []  # mismo día: nada
    clock.now = datetime(2026, 11, 15, 6, 0)
    await session.refresh()
    assert session.current.day == date(2026, 11, 15)
    assert moves == [(first.id, session.id)]
    assert session.id_for_key(first.session_key) == first.id  # ayer sigue en el índice


async def test_the_day_follows_the_home_timezone(service, monkeypatch):
    """El servidor va en UTC y la casa no: el corte es a las 5 de la casa."""
    import time

    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        monkeypatch.setattr(conv_mod, "_now", lambda: datetime(2026, 7, 15, 3, 30))
        first = await service.default_for("tv", "main")
        assert first.day == date(2026, 7, 14)
        with Session(service._get_engine()) as s:
            home = s.get(HomeRecord, DEFAULT_HOME_ID)
            home.timezone = "Europe/Madrid"  # allí son las 5:30
            s.add(home)
            s.commit()
        session = SessionConversation(first, explicit=False, service=service)
        await session.refresh()
        assert session.current.day == date(2026, 7, 15)
        assert await service.default_for("tv", "main") == session.current
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize("make", ["created", "explicit_default"])
async def test_a_chosen_conversation_never_changes_day(service, clock, make):
    if make == "created":
        conv, explicit = await service.create("tv", "main"), True
    else:
        conv, explicit = await service.default_for("tv", "main"), True
    session = SessionConversation(conv, explicit=explicit, service=service)
    clock.now = datetime(2026, 11, 20, 12, 0)
    await session.refresh()
    assert session.current == conv


async def test_without_db_the_turn_stays_in_its_conversation(service, clock, caplog):
    first = await service.default_for("tv", "main")
    session = SessionConversation(first, explicit=False, service=service)
    clock.now = datetime(2026, 11, 15, 6, 0)

    async def broken(*a, **k):
        raise RuntimeError("database is locked")

    service.default_for = broken
    await session.refresh()
    assert session.current == first
    assert "database is locked" not in caplog.text


# ── Sesiones vivas y reparto del push ─────────────────────────────────────


async def test_a_session_that_left_its_channel_never_aborts_on_that_key(make_bridge):
    """5.0 (#406): una sesión que se va (aquí, revocada) deja el canal; después, ni corta nada en
    él ni aborta en su clave (solo el canal aborta)."""
    from tests.fakes.bridge import push

    bridge, _ = make_bridge()
    await push(bridge, ("turn_start", bridge.conversation.session_key))
    await asyncio.wait_for(bridge.revoke(), 2)
    assert await bridge.turns.cancel("cancelled") == (False, None)
    await bridge.close_all()


def _conv(cid, client="tv", agent="main"):
    return Conversation(cid, client, agent, session_key_for(agent, cid), "default", date(2026, 11, 14))


def test_several_sessions_of_a_client_share_a_conversation():
    """5.0 (#406): abrir una conversación en otra sesión ya no desplaza a nadie (4102 retirado):
    las dos quedan registradas, y la conversación, indexada para su push."""
    reg = ClientRegistry()
    old, new = object(), object()
    reg.register("tv", old, _conv("c1"))
    reg.register("tv", new, _conv("c1"))
    assert reg.for_client("tv") == [old, new]
    assert reg.index.get(session_key_for("main", "c1")).id == "c1"
    reg.unregister("tv", old)  # el cierre tardío de la vieja no quita a la nueva
    assert reg.for_client("tv") == [new] and reg.get("tv") is new


def _hub(*conversations):
    index = ConversationIndex()
    for conversation in conversations:
        index.add(conversation)
    return ChannelHub(index=index)


def test_push_goes_to_the_channel_of_its_conversation():
    """5.0 (#406): el push va al canal de su conversación (el índice, síncrono), que lo reparte
    a las sesiones adjuntas; ya no a una sesión (`ClientRegistry.route` desaparece)."""
    hub = _hub(_conv("c1", "web"), _conv("c2", "web"))
    c1 = hub.channel_for(session_key_for("main", "c1"))
    assert c1 is not None and c1.conversation.id == "c1"
    assert hub.channel_for(session_key_for("main", "c1")) is c1  # the live one, not a new one
    assert hub.channel_for(session_key_for("main", "c2")).conversation.id == "c2"


def test_push_of_a_conversation_resolves_its_own_channel_through_the_index():
    """El push de la conversación de ayer va al canal de esa conversación (resuelto por el
    índice, aunque ninguna sesión lo tenga abierto), no al de hoy."""
    hub = _hub(_conv("yesterday"), _conv("today"))
    channel = hub.channel_for(session_key_for("main", "yesterday"))
    assert channel is not None and channel.conversation.id == "yesterday"
    assert channel is not hub.channel_for(session_key_for("main", "today"))


def test_push_of_a_key_without_a_conversation_goes_nowhere():
    hub = _hub(_conv("today"))
    assert hub.channel_for("agent:main:tv") is None
    assert len(hub) == 0
