"""Temporizadores, recordatorios y avisos guardados (`services/automations.py`): BD en un fichero,
`EventHub` de verdad y un reloj que se mueve a mano. Solo texto sintético."""

import asyncio
import json
import logging
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from fogar_gateway.db import database
from fogar_gateway.db.models import (
    AuditEventRecord,
    AutomationRecord,
    ClientRecord,
    ConversationRecord,
    HomeRecord,
    MembershipRecord,
    NoticeRecord,
    RoleRecord,
    UserRecord,
)
from fogar_gateway.models.schemas import Client, ClientConfig
from fogar_gateway.services import automations as au
from fogar_gateway.services.events import EventHub

START = datetime(2026, 12, 25, 18, 0, tzinfo=UTC)
SECRET = "texto-sintetico-centinela"


class Clock:
    def __init__(self):
        self.at = START

    def __call__(self):
        return self.at

    def forward(self, **kw):
        self.at += timedelta(**kw)


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(au, "_now", clock)
    return clock


@pytest.fixture
def db(monkeypatch, tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'g.db'}", connect_args={"check_same_thread": False},
        hide_parameters=True,
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    with Session(engine) as s:
        s.get_one(HomeRecord, "home").timezone = "Europe/Madrid"
        for uid in ("ana", "bea"):
            s.add(UserRecord(id=uid, username=uid, display_name=uid, password_hash="h"))
        s.commit()
        for uid in ("ana", "bea"):
            s.add(MembershipRecord(user_id=uid, home_id="home", role="member"))
        for cid, uid in (("tv", None), ("ana-mac", "ana"), ("ana-phone", "ana"), ("bea-mac", "bea")):
            s.add(ClientRecord(id=cid, name=cid, key_hash=cid, user_id=uid))
        s.commit()
        s.get_one(MembershipRecord, ("ana", "home")).notify_client_id = "ana-phone"
        s.get_one(HomeRecord, "home").notify_client_id = "tv"
        s.add(ConversationRecord(
            id="c-otro", client_id="tv", agent="Otro", session_key="k", kind="created"))
        s.commit()
    return engine


@pytest.fixture
def hub():
    return EventHub(SimpleNamespace(channels=lambda: [], drop_if_idle=lambda *a: None))


@pytest.fixture
def service(db, hub, clock):
    return au.Automations(hub)


def _open(hub, client_id, user_id=None, *, agents=None, home_id="home", **config):
    client = Client(id=client_id, key_hash="k", is_active=True, user_id=user_id, home_id=home_id,
                    agents=agents)
    return hub.open(client, ClientConfig(**config))


def _events(device):
    return [json.loads(line.split("data: ", 1)[1]) for _, line in device._buffer]


def _kinds(device):
    return [e["type"] for e in _events(device)]


async def _create(service, fields=None, *, owner="ana", client="ana-mac", key="k1", conv=None):
    return await service.create(
        fields or {"kind": "timer", "in_s": 600, "text": SECRET}, home_id="home",
        owner_user_id=owner, created_by_user_id=owner, client_id=client, conversation_id=conv,
        request_key=key,
    )


def _rows(db, model):
    with Session(db) as s:
        return list(s.exec(select(model)).all())


ANA = au.Viewer("home", frozenset({None, "ana"}))
BEA = au.Viewer("home", frozenset({None, "bea"}))
TV = au.Viewer("home", frozenset({None}))


# -- crear ------------------------------------------------------------------------------


@pytest.mark.parametrize("fields", [
    {},
    {"kind": "alarm", "in_s": 5},
    {"kind": ["timer"], "in_s": 5},
    {"kind": "timer"},
    {"kind": "timer", "in_s": 0},
    {"kind": "timer", "in_s": True},
    {"kind": "timer", "in_s": 5.0},
    {"kind": "timer", "in_s": "5"},
    {"kind": "timer", "in_s": 10**400},
    {"kind": "timer", "in_s": 367 * 86400},
    {"kind": "timer", "in_s": 5, "days": ["mon"]},
    {"kind": "timer", "in_s": 5, "days": False},
    {"kind": "timer", "in_s": 5, "days": ""},
    {"kind": "timer", "in_s": 5, "extra": 1},
    {"kind": "timer", "in_s": 5, "text": 3},
    {"kind": "timer", "in_s": 5, "text": "x" * 501},
    {"kind": "timer", "at": "2026-12-26T09:00:00"},
    {"kind": "reminder", "in_s": 5},
    {"kind": "reminder", "in_s": 5, "text": " \u200b "},
    {"kind": "reminder", "in_s": 5, "at": "2026-12-26T09:00:00", "text": "a"},
    {"kind": "reminder", "at": "2026-12-26", "text": "a"},
    {"kind": "reminder", "at": "2026-12-26T09:00:00Z", "text": "a"},
    {"kind": "reminder", "at": "2026-12-26T09:00:00+01:00", "text": "a"},
    {"kind": "reminder", "at": "2026-02-30T09:00:00", "text": "a"},
    {"kind": "reminder", "at": "9999-12-31T23:59:59", "text": "a"},
    {"kind": "reminder", "at": "2028-01-05T09:00:00", "text": "a"},
    {"kind": "reminder", "at": "2026-12-26T09:00:00", "text": "a", "days": ["lun"]},
    {"kind": "reminder", "at": "2026-12-26T09:00:00", "text": "a", "days": "mon"},
    {"kind": "reminder", "at": "2026-12-26T09:00:00", "text": "a", "days": [["mon"]]},
])
async def test_what_does_not_fit_is_invalid_automation(service, db, fields):
    with pytest.raises(au.AutomationError) as e:
        await _create(service, fields or {"nada": 1})
    assert e.value.code == "invalid_automation" and SECRET not in str(e.value)
    assert _rows(db, AutomationRecord) == []


@pytest.mark.parametrize("fields, next_at", [
    ({"kind": "timer", "in_s": 600}, "2026-12-25T18:10:00Z"),
    ({"kind": "reminder", "in_s": 60, "text": "a"}, "2026-12-25T18:01:00Z"),
    ({"kind": "reminder", "at": "2026-12-26T09:00", "text": "a"}, "2026-12-26T08:00:00Z"),
    # Con días: la primera vez es el primer elegido desde `at`, aunque `at` ya haya pasado.
    ({"kind": "reminder", "at": "2026-12-26T09:00:00", "text": "a", "days": ["mon"]},
     "2026-12-28T08:00:00Z"),
    ({"kind": "reminder", "at": "2020-01-01T09:00:00", "text": "a", "days": ["mon", "mon"]},
     "2026-12-28T08:00:00Z"),
])
async def test_when_it_is_due(service, fields, next_at):
    row, created = await _create(service, fields)
    assert created and au.view_automation(row, "ana-mac")["next_at"] == next_at


async def test_the_contract_shape(service, clock):
    clock.forward(microseconds=300_000)  # nunca antes de lo pedido, y en segundos enteros
    row, _ = await _create(service, {"kind": "timer", "in_s": 600, "text": " pasta\ud800\n"})
    assert au.view_automation(row, "ana-mac") == {
        "id": row.id, "kind": "timer", "text": "pasta", "next_at": "2026-12-25T18:10:01Z",
        "duration_s": 600, "local_time": None, "days": [], "owner": "person", "conversation": None,
        "device": {"id": "ana-mac", "name": "ana-mac", "self": True},
        "created_at": "2026-12-25T18:00:00Z",
    }
    row, _ = await _create(
        service, {"kind": "reminder", "at": "2026-12-26T09:00", "text": "a", "days": ["tue", "mon"]},
        owner=None, client=None, key="k2",
    )
    view = au.view_automation(row, "tv")
    assert (view["local_time"], view["days"], view["owner"], view["device"], view["duration_s"]) == (
        "2026-12-26T09:00:00", ["mon", "tue"], "home", None, None)


async def test_past_and_missing_timezone(service, db):
    async def code(at):
        with pytest.raises(au.AutomationError) as e:
            await _create(service, {"kind": "reminder", "text": "a", "at": at})
        return e.value.code

    assert await code("2026-12-25T19:00:00") == "in_the_past"  # ahora mismo en Madrid
    assert await code("0001-01-01T00:00:00") == "in_the_past"
    with Session(db) as s:
        s.get_one(HomeRecord, "home").timezone = None
        s.commit()
    assert await code("2026-12-26T09:00:00") == "timezone_not_set"
    assert (await _create(service))[1]  # un temporizador no la necesita


async def test_a_retry_returns_the_same_even_when_it_would_no_longer_fit(service, db, clock, monkeypatch):
    monkeypatch.setattr(au, "MAX_ACTIVE", 1)
    fields = {"kind": "reminder", "text": "a", "at": "2026-12-25T19:05:00"}
    row, created = await _create(service, fields)
    clock.forward(hours=1)  # ya pasó, y el cupo está lleno
    again, created_again = await _create(service, fields)
    assert (created, created_again, again.id) == (True, False, row.id)
    assert len(_rows(db, AutomationRecord)) == 1


async def test_simultaneous_retries_create_one(service, db):
    done = await asyncio.gather(*(_create(service) for _ in range(5)))
    assert len({row.id for row, _ in done}) == 1 and sum(c for _, c in done) == 1


async def test_a_caller_that_leaves_half_way_still_wakes_the_clock(service, hub, monkeypatch):
    mac, inside, go = _open(hub, "ana-mac", "ana"), threading.Event(), threading.Event()
    lock = au.write_lock

    def slow(session):
        inside.set()
        go.wait(5)
        lock(session)

    monkeypatch.setattr(au, "write_lock", slow)
    task = asyncio.create_task(_create(service))
    await asyncio.to_thread(inside.wait, 5)
    task.cancel()
    await asyncio.wait({task})
    go.set()
    async with asyncio.timeout(5):
        while not service._wake.is_set():
            await asyncio.sleep(0.01)
    assert _kinds(mac) == ["automations_changed"]


async def test_the_limit_is_per_person_and_for_the_home(service, monkeypatch):
    monkeypatch.setattr(au, "MAX_ACTIVE", 2)
    first, _ = await _create(service, key="a1")
    await _create(service, key="a2")
    with pytest.raises(au.AutomationError) as e:
        await _create(service, key="a3")
    assert e.value.code == "automations_limit"
    assert (await _create(service, owner="bea", client="bea-mac", key="b1"))[1]
    assert (await _create(service, owner=None, client="tv", key="h1"))[1]
    assert await service.cancel(ANA, first.id)  # una cancelada no cuenta
    assert (await _create(service, key="a3"))[1]


# -- ver y cancelar ---------------------------------------------------------------------


async def test_private_is_only_for_its_person_and_common_for_the_home(service, hub, clock):
    mac, phone = _open(hub, "ana-mac", "ana"), _open(hub, "ana-phone", "ana")
    bea, tv = _open(hub, "bea-mac", "bea"), _open(hub, "tv")
    away = _open(hub, "otra-casa", home_id="h2")
    private, _ = await _create(service)
    assert [r.id for r in await service.list_active(ANA)] == [private.id]
    assert await service.list_active(BEA) == [] == await service.list_active(TV)
    assert not await service.cancel(BEA, private.id) and not await service.cancel(TV, private.id)
    clock.forward(minutes=10)
    await service.tick()
    [notice] = await service.unseen(ANA)
    assert await service.unseen(BEA) == [] == await service.unseen(TV)
    for viewer in (BEA, TV):
        assert await service.notice(viewer, notice.id) is None
        assert not await service.mark_seen(viewer, notice.id, user_id="bea", client_id="bea-mac")
    assert await service.mark_seen(ANA, notice.id, user_id="ana", client_id="ana-mac")
    assert _kinds(mac) == _kinds(phone) == [
        "automations_changed", "notice", "automations_changed", "notice_seen"]
    assert _events(bea) == [] == _events(tv)

    common, _ = await _create(service, owner=None, client="tv", key="h")
    assert _kinds(bea) == _kinds(tv) == ["automations_changed"]
    assert [r.id for r in await service.list_active(BEA)] == [common.id]
    assert _events(away) == []


async def test_common_of_an_agent_you_cannot_use_is_not_seen(service, hub):
    main = au.Viewer("home", frozenset({None, "bea"}), frozenset({"main"}))
    limited, other = _open(hub, "bea-mac", "bea", agents=frozenset({"main"})), _open(hub, "tv")
    row, _ = await _create(service, owner=None, client="tv", conv="c-otro")
    assert await service.list_active(main) == [] and not await service.cancel(main, row.id)
    assert _events(limited) == [] and _kinds(other) == ["automations_changed"]
    loose, _ = await _create(service, owner=None, client="tv", key="k2")  # sin conversación: de todos
    assert [r.id for r in await service.list_active(main)] == [loose.id]


async def test_the_agent_viewer_only_reaches_its_conversations_owner(service):
    private, _ = await _create(service, key="p")
    common, _ = await _create(service, owner=None, client="tv", key="c")
    in_private = au.Viewer("home", frozenset({"ana"}))
    assert [r.id for r in await service.list_active(in_private)] == [private.id]
    assert [r.id for r in await service.list_active(TV)] == [common.id]


async def test_cancel_is_idempotent_and_what_ended_is_gone(service, hub, clock):
    row, _ = await _create(service)
    mac = _open(hub, "ana-mac", "ana")
    assert await service.cancel(ANA, row.id) and await service.cancel(ANA, row.id)
    assert _kinds(mac) == ["automations_changed"]
    clock.forward(minutes=10)
    await service.tick()
    assert await service.unseen(ANA) == []
    ended, _ = await _create(service, key="k2")
    clock.forward(minutes=10)
    await service.tick()
    assert not await service.cancel(ANA, ended.id) and not await service.cancel(ANA, "no-existe")


# -- disparar ---------------------------------------------------------------------------


async def test_restart_before_during_and_after_the_time(db, hub, clock):
    """Antes: espera. Durante: guardado y sin repartir, está en `/notices` y no se repite.
    Después: avisa tarde, una vez."""
    row, _ = await _create(au.Automations(hub))
    clock.forward(minutes=9)
    assert await au.Automations(hub).tick() == au.MAX_SLEEP_S  # queda un minuto
    assert _rows(db, NoticeRecord) == []

    clock.forward(minutes=1)
    assert au._fire(row.id) is not None  # y aquí se muere el proceso, antes de repartir
    restarted = au.Automations(hub)
    await restarted.tick()
    [notice] = await restarted.unseen(ANA)
    assert au.iso(notice.due_at) == "2026-12-25T18:10:00Z" and len(_rows(db, NoticeRecord)) == 1

    await _create(restarted, key="k2")
    clock.forward(hours=2)  # apagado a la hora
    late = au.Automations(hub)
    await late.tick()
    await late.tick()
    notice = (await late.unseen(ANA))[-1]
    view = au.view_notice(notice, "ana-mac")
    assert view["late"] and not view["ring"]  # un temporizador de hace rato no suena
    assert len(_rows(db, NoticeRecord)) == 2


async def test_a_crash_before_the_commit_leaves_nothing_and_fires_later(service, db, clock, monkeypatch):
    row, _ = await _create(service)
    clock.forward(minutes=10)
    commit = Session.commit

    def boom(self):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(Session, "commit", boom)
    with pytest.raises(RuntimeError):
        au._fire(row.id)
    monkeypatch.setattr(Session, "commit", commit)
    assert _rows(db, NoticeRecord) == [] and _rows(db, AutomationRecord)[0].status == "active"
    await service.tick()
    assert len(_rows(db, NoticeRecord)) == 1


async def test_cancel_and_fire_at_once_never_both(service, db, clock):
    """Dos conexiones de verdad a la vez: o avisa o se cancela."""
    for n in range(12):
        row, _ = await _create(service, key=f"k{n}")
        clock.forward(minutes=10)
        gate = threading.Barrier(2)

        def fire(automation_id=row.id, gate=gate):
            gate.wait()
            return au._fire(automation_id)

        async def cancel(automation_id=row.id, gate=gate):
            await asyncio.to_thread(gate.wait)
            return await service.cancel(ANA, automation_id)

        fired, cancelled = await asyncio.gather(asyncio.to_thread(fire), cancel())
        assert (fired is not None) != cancelled
        stored = [r for r in _rows(db, NoticeRecord) if r.automation_id == row.id]
        assert len(stored) == (0 if cancelled else 1)


async def test_a_repeated_one_keeps_its_local_hour_and_only_the_last_miss_warns(service, db, clock):
    clock.at = datetime(2027, 3, 26, 12, 0, tzinfo=UTC)  # viernes; el domingo cambia la hora
    await _create(service, {"kind": "reminder", "text": "a", "at": "2027-03-27T09:00:00",
                            "days": list(au.DAYS)})
    clock.at = datetime(2027, 3, 27, 8, 0, tzinfo=UTC)
    await service.tick()
    [row] = await service.list_active(ANA)
    assert au.iso(row.next_at) == "2027-03-28T07:00:00Z"  # las 9:00, ya en verano
    clock.at = datetime(2027, 4, 20, 12, 0, tzinfo=UTC)  # semanas apagado
    await service.tick()
    assert [au.iso(n.due_at) for n in await service.unseen(ANA)] == ["2027-04-20T07:00:00Z"]
    assert au.iso((await service.list_active(ANA))[0].next_at) == "2027-04-21T07:00:00Z"


async def test_a_repeated_one_survives_a_home_without_timezone(service, db, clock):
    await _create(service, {"kind": "reminder", "text": "a", "at": "2026-12-26T09:00:00",
                            "days": list(au.DAYS)})
    with Session(db) as s:
        s.get_one(HomeRecord, "home").timezone = None
        s.commit()
    clock.at = datetime(2026, 12, 26, 8, 0, tzinfo=UTC)
    await service.tick()
    assert len(await service.unseen(ANA)) == 1
    assert au.iso((await service.list_active(ANA))[0].next_at) == "2026-12-27T08:00:00Z"


@pytest.mark.parametrize("zone, at, day", [
    ("Europe/Madrid", "2026-12-28T00:30:00", "mon"),  # aún domingo en UTC
    ("America/Los_Angeles", "2026-12-28T20:00:00", "mon"),  # ya martes en UTC
    ("Pacific/Auckland", "2026-12-28T09:00:00", "mon"),  # +13, aún domingo
])
async def test_without_timezone_it_stays_on_its_day(service, db, clock, zone, at, day):
    with Session(db) as s:
        s.get_one(HomeRecord, "home").timezone = zone
        s.commit()
    row, _ = await _create(service, {"kind": "reminder", "text": "a", "at": at, "days": [day]})
    with Session(db) as s:
        s.get_one(HomeRecord, "home").timezone = None
        s.commit()
    clock.at = row.next_at
    await service.tick()
    assert (await service.list_active(ANA))[0].next_at == row.next_at + timedelta(days=7)


async def test_a_retired_device_is_no_longer_named(service, db):
    await _create(service)
    with Session(db) as s:
        s.get_one(ClientRecord, "ana-mac").retired_at = START
        s.commit()
    [row] = await service.list_active(ANA)
    assert au.view_automation(row, "ana-phone")["device"] is None


async def test_a_new_timezone_moves_what_goes_by_local_time(service, db, hub):
    await _create(service, {"kind": "reminder", "text": "a", "at": "2026-12-26T09:00:00"}, key="r")
    await _create(service, key="t")
    with Session(db) as s:
        home = s.get_one(HomeRecord, "home")
        home.timezone = "America/New_York"
        au.move_to_timezone(s, home)
        s.commit()
    mac, tv = _open(hub, "ana-mac", "ana"), _open(hub, "tv")
    await service.timezone_changed("home")
    assert [au.iso(r.next_at) for r in await service.list_active(ANA)] == [
        "2026-12-25T18:10:00Z", "2026-12-26T14:00:00Z"]
    assert _kinds(mac) == ["automations_changed"] and _events(tv) == []


async def test_one_that_fails_does_not_stop_the_rest_nor_spin(service, clock, monkeypatch, caplog):
    bad, _ = await _create(service, key="bad")
    good, _ = await _create(service, key="good")
    clock.forward(minutes=10)
    fire = au._fire

    def flaky(automation_id):
        if automation_id == bad.id:
            raise RuntimeError(SECRET)
        return fire(automation_id)

    monkeypatch.setattr(au, "_fire", flaky)
    assert await service.tick() == au.RETRY_S
    assert len(await service.unseen(ANA)) == 1
    assert "RuntimeError" in caplog.text and SECRET not in caplog.text


async def test_the_loop_wakes_up_when_something_sooner_is_created(service, monkeypatch):
    monkeypatch.setattr(au, "_now", lambda: datetime.now(UTC))
    task = asyncio.create_task(service.run())
    try:
        await asyncio.sleep(0.05)  # dormido, sin nada pendiente: 60 s
        await _create(service, {"kind": "timer", "in_s": 1})
        async with asyncio.timeout(5):
            while not await service.unseen(ANA):
                await asyncio.sleep(0.05)
    finally:
        task.cancel()
        await asyncio.wait({task})


async def test_the_loop_survives_a_broken_database(service, monkeypatch):
    calls = []

    async def tick():
        calls.append(1)
        raise RuntimeError("bd")

    monkeypatch.setattr(service, "tick", tick)
    monkeypatch.setattr(au, "RETRY_S", 0.01)
    task = asyncio.create_task(service.run())
    await asyncio.sleep(0.1)
    assert len(calls) > 1 and not task.done()
    task.cancel()
    await asyncio.wait({task})


# -- dónde suena ------------------------------------------------------------------------


async def _ringing(service, hub, clock, fields, **kw):
    """Quién recibe `ring` al dispararse, entre los aparatos que lo ven."""
    devices = {cid: _open(hub, cid, uid) for cid, uid in (
        ("tv", None), ("ana-mac", "ana"), ("ana-phone", "ana"), ("bea-mac", "bea"))}
    await _create(service, fields, **kw)
    clock.forward(minutes=10)
    await service.tick()
    return {cid for cid, d in devices.items() for e in _events(d)
            if e["type"] == "notice" and e["notice"]["ring"]}


TIMER, REMINDER = {"kind": "timer", "in_s": 600}, {"kind": "reminder", "in_s": 600, "text": "a"}


@pytest.mark.parametrize("fields, kw, rings", [
    (TIMER, {}, {"ana-mac"}),  # donde se pidió
    (REMINDER, {}, {"ana-phone"}),  # su dispositivo de avisos
    (REMINDER, {"owner": None, "client": "ana-mac"}, {"tv"}),  # el del hogar
    (TIMER, {"owner": None, "client": "bea-mac"}, {"bea-mac"}),
    (REMINDER, {"owner": "bea", "client": "bea-mac"}, set()),  # sin elegir: se ve y no suena
])
async def test_where_it_rings(service, hub, clock, fields, kw, rings):
    assert await _ringing(service, hub, clock, fields, **kw) == rings


@pytest.mark.parametrize("change", [{"is_active": False}, {"retired_at": START}])
async def test_a_timer_falls_back_to_the_notify_device(service, db, hub, clock, change):
    with Session(db) as s:
        for field, value in change.items():
            setattr(s.get_one(ClientRecord, "ana-mac"), field, value)
        s.commit()
    assert await _ringing(service, hub, clock, TIMER) == {"ana-phone"}


@pytest.mark.parametrize("permissions, asked, chosen", [
    ('[]', {"tv"}, None), ('["chat"]', {"ana-mac"}, "ana-phone")])
async def test_a_device_whose_role_cannot_read_notices_does_not_ring(
    service, db, hub, clock, permissions, asked, chosen
):
    with Session(db) as s:
        s.add(RoleRecord(id="r", name="r", permissions=permissions))
        s.commit()
        s.get_one(MembershipRecord, ("ana", "home")).role_id = "r"
        s.commit()
    # Pedido en su aparato: suena en el del hogar.
    assert await _ringing(service, hub, clock, TIMER, owner=None) == asked
    with Session(db) as s:
        s.get_one(HomeRecord, "home").notify_client_id = "ana-phone"
        s.commit()
    # Su aparato es el dispositivo de avisos del hogar.
    await _create(service, REMINDER, owner=None, client="tv", key="k2")
    clock.forward(minutes=10)
    await service.tick()
    assert {r.ring_client_id for r in await service.unseen(TV) if r.kind == "reminder"} == {chosen}


async def test_a_device_without_the_scope_does_not_ring(service, db, hub, clock):
    with Session(db) as s:
        for client_id in ("ana-mac", "tv"):
            s.get_one(ClientRecord, client_id).scopes = "[]"
        s.commit()
    assert await _ringing(service, hub, clock, TIMER) == {"ana-phone"}
    await _create(service, REMINDER, owner=None, client="tv", key="k2")
    clock.forward(minutes=10)
    await service.tick()
    assert [n.ring_client_id for n in await service.unseen(TV)] == [None]


async def test_with_notices_off_only_the_timer_asked_there_arrives(service, db, hub, clock):
    with Session(db) as s:
        for client_id in ("ana-mac", "ana-phone"):
            s.get_one(ClientRecord, client_id).push_enabled = False
        s.commit()
    mac = _open(hub, "ana-mac", "ana", push_enabled=False)
    phone = _open(hub, "ana-phone", "ana", push_enabled=False)  # y es su dispositivo de avisos
    await _create(service, TIMER, key="t")
    await _create(service, REMINDER, key="r")
    clock.forward(minutes=10)
    await service.tick()
    [event] = [e for e in _events(mac) if e["type"] == "notice"]
    assert (event["notice"]["kind"], event["notice"]["ring"]) == ("timer", True)
    assert "notice" not in _kinds(phone) and len(await service.unseen(ANA)) == 2


async def test_what_the_gateway_must_say_aloud(service, clock):
    rung = []
    service.on_ring = rung.append
    await _create(service, {"kind": "timer", "in_s": 600}, key="t")
    await _create(service, {**REMINDER, "text": "pasta"}, key="r")
    clock.forward(minutes=10)
    await service.tick()
    assert sorted(rung) == ["ana-mac", "ana-phone"]
    [timer], [reminder] = await service.to_speak(ANA, "ana-mac"), await service.to_speak(ANA, "ana-phone")
    assert (au.spoken_text(timer), au.spoken_text(reminder)) == ("Ha terminado el temporizador", "pasta")
    assert await service.mark_seen(ANA, reminder.id, user_id=None, client_id="ana-phone")
    clock.forward(minutes=10)  # el temporizador ya no suena
    assert await service.to_speak(ANA, "ana-mac") == [] == await service.to_speak(ANA, "ana-phone")


async def test_a_deactivated_person_gets_nothing_delivered(service, db, hub, clock):
    mac = _open(hub, "ana-mac", "ana")  # aunque su stream siguiera abierto
    await _create(service)
    with Session(db) as s:
        s.get_one(UserRecord, "ana").is_active = False
        s.commit()
    clock.forward(minutes=10)
    await service.tick()
    assert "notice" not in _kinds(mac)
    assert len(_rows(db, NoticeRecord)) == 1 and _rows(db, AutomationRecord)[0].status == "ended"


async def test_who_created_it_is_kept_apart_from_the_owner(service, db):
    await service.create(TIMER, home_id="home", owner_user_id=None, created_by_user_id="ana",
                         client_id="tv", conversation_id=None, request_key="a")
    await service.create(TIMER, home_id="home", owner_user_id="ana", created_by_user_id=None,
                         client_id="tv", conversation_id=None, request_key="b")
    assert {(r.owner_user_id, r.created_by_user_id) for r in _rows(db, AutomationRecord)} == {
        (None, "ana"), ("ana", None)}


async def test_late_and_ring_are_of_now(service, clock):
    await _create(service)
    clock.forward(minutes=10)
    await service.tick()

    async def view():
        return au.view_notice((await service.unseen(ANA))[0], "ana-mac")

    first = await view()
    assert (first["ring"], first["late"], first["ring_until"]) == (True, False, "2026-12-25T18:20:00Z")
    clock.forward(seconds=61)
    assert ((await view())["ring"], (await view())["late"]) == (True, True)
    clock.forward(minutes=9)
    assert (await view())["ring"] is False


# -- visto, limpieza y privacidad --------------------------------------------------------


async def test_two_devices_and_seen(service, db, hub, clock):
    await _create(service)
    clock.forward(minutes=10)
    await service.tick()
    mac, phone = _open(hub, "ana-mac", "ana"), _open(hub, "ana-phone", "ana")
    [notice] = await service.unseen(ANA)
    done = await asyncio.gather(*(
        service.mark_seen(ANA, notice.id, user_id="ana", client_id=c) for c in ("ana-mac", "ana-phone")
    ))
    assert done == [True, True] and await service.unseen(ANA) == []
    assert _events(mac) == _events(phone) == [{"type": "notice_seen", "id": notice.id}]
    [record] = _rows(db, NoticeRecord)
    assert record.seen_by_user_id == "ana" and record.seen_by_client_id in ("ana-mac", "ana-phone")


async def test_a_repeated_one_nobody_sees_does_not_pile_up(service, db, hub, clock):
    await _create(service, {"kind": "reminder", "text": "a", "at": "2026-12-26T09:00:00",
                            "days": list(au.DAYS)})
    await _create(service, {"kind": "reminder", "in_s": 60, "text": "otro"}, key="k2")
    phone = _open(hub, "ana-phone", "ana")
    for _ in range(14):
        clock.forward(days=1)
        await service.tick()
    series = [n for n in _rows(db, NoticeRecord) if n.text == "a"]
    last = max(series, key=lambda n: n.due_at)
    assert len(series) == 14
    # El de otra automatización sigue ahí; de la repetida, solo el último.
    unseen = await service.unseen(ANA)
    assert [n.text for n in unseen] == ["otro", "a"] and unseen[1].id == last.id
    events = [e for e in _events(phone) if e["type"] != "automations_changed"]
    assert {e["id"] for e in events if e["type"] == "notice_seen"} == {
        n.id for n in series} - {last.id}
    # Cada uno se retira justo antes de anunciar el siguiente.
    assert [e["type"] for e in events][-4:] == ["notice_seen", "notice"] * 2


async def test_one_seen_before_it_is_delivered_is_not_announced(service, hub, clock, monkeypatch):
    phone, rang = _open(hub, "ana-phone", "ana"), []
    service.on_ring = rang.append
    await _create(service)
    clock.forward(minutes=10)
    loop, fire = asyncio.get_running_loop(), au._fire

    def seen_at_once(automation_id):
        fired = fire(automation_id)
        asyncio.run_coroutine_threadsafe(
            service.mark_seen(ANA, fired.notice.id, user_id="ana", client_id="ana-mac"), loop
        ).result(5)
        return fired

    monkeypatch.setattr(au, "_fire", seen_at_once)
    await service.tick()
    assert _kinds(phone) == ["automations_changed", "notice_seen", "automations_changed"]
    assert rang == []


async def _snooze(service, notice, viewer=ANA, *, user="ana", client="ana-phone", key="s1", in_s=300):
    return await service.snooze(
        viewer, notice.id, in_s, user_id=user, client_id=client, request_key=key)


async def _noticed(service, clock, viewer=ANA, fields=None, **kw):
    await _create(service, fields or {"kind": "reminder", "in_s": 600, "text": "a"}, **kw)
    clock.forward(minutes=10)
    await service.tick()
    return (await service.unseen(viewer))[-1]


async def test_snoozing_a_household_notice_keeps_it_the_households(service, db, hub, clock):
    notice = await _noticed(service, clock, TV, owner=None, client="tv")
    mac, tv = _open(hub, "ana-mac", "ana"), _open(hub, "tv")
    row, created = await _snooze(service, notice)
    assert created and (row.kind, row.text, row.owner_user_id, row.conversation_id, row.client_id) == (
        "reminder", "a", None, None, "ana-phone")
    assert au.iso(row.next_at) == "2026-12-25T18:15:00Z"
    assert await service.unseen(TV) == []
    await asyncio.sleep(0)
    assert _kinds(mac) == _kinds(tv) == ["notice_seen", "automations_changed"]
    [stored] = [r for r in _rows(db, AutomationRecord) if r.id == row.id]
    assert stored.created_by_user_id == "ana"
    again, created = await _snooze(service, notice)  # el reintento lo encuentra ya visto
    assert (again.id, created) == (row.id, False)


async def test_two_people_snoozing_at_once_create_one(service, db, clock):
    notice = await _noticed(service, clock, TV, owner=None, client="tv")
    done = await asyncio.gather(
        _snooze(service, notice, key="a"),
        _snooze(service, notice, BEA, user="bea", client="bea-mac", key="b"),
        return_exceptions=True,
    )
    [error] = [d for d in done if isinstance(d, au.AutomationError)]
    assert error.code == "notice_seen"
    assert len([r for r in _rows(db, AutomationRecord) if r.status == "active"]) == 1


async def test_a_snooze_that_fails_leaves_the_notice_unseen(service, db, clock, monkeypatch):
    notice = await _noticed(service, clock)

    async def code(viewer=ANA, **kw):
        with pytest.raises(au.AutomationError) as e:
            await _snooze(service, notice, viewer, **kw)
        return e.value.code

    for in_s in (None, 0, True, "5", 367 * 86400):
        assert await code(in_s=in_s) == "invalid_automation"
    assert await code(BEA) == await code(TV) == "notice_not_found"
    monkeypatch.setattr(au, "MAX_ACTIVE", 0)
    assert await code() == "automations_limit"
    assert [n.id for n in await service.unseen(ANA)] == [notice.id]


async def test_snoozing_leaves_the_series_alone(service, clock):
    clock.at = datetime(2026, 12, 26, 7, 50, tzinfo=UTC)
    notice = await _noticed(service, clock, fields={
        "kind": "reminder", "text": "a", "at": "2026-12-26T09:00:00", "days": list(au.DAYS)})
    row, _ = await _snooze(service, notice)
    assert row.days == () and [au.iso(r.next_at) for r in await service.list_active(ANA)] == [
        "2026-12-26T08:05:00Z", "2026-12-27T08:00:00Z"]


async def test_unseen_notices_have_a_cap_per_owner(service, db, clock, monkeypatch):
    monkeypatch.setattr(au, "MAX_UNSEEN", 2)
    await _create(service, owner=None, client="tv", key="home")
    for n in range(4):
        await _create(service, {"kind": "timer", "in_s": 600 + n}, key=f"k{n}")
    clock.forward(minutes=11)
    await service.tick()
    assert [au.iso(n.due_at) for n in await service.unseen(ANA)] == [
        "2026-12-25T18:10:00Z", "2026-12-25T18:10:02Z", "2026-12-25T18:10:03Z"]
    assert len(await service.unseen(TV)) == 1


async def test_what_others_have_is_not_even_read(service, clock, monkeypatch):
    await _create(service)
    clock.forward(minutes=10)
    await service.tick()
    looked = []
    monkeypatch.setattr(au, "_ring_device", lambda _, notice: looked.append(notice.id))
    assert await service.unseen(BEA) == [] == looked


async def test_cleanup_after_thirty_days(service, db, clock):
    await _create(service, key="fired")
    cancelled, _ = await _create(service, key="cancelled")
    await service.cancel(ANA, cancelled.id)
    await _create(service, {"kind": "reminder", "text": "a", "at": "2027-06-01T09:00:00"}, key="far")
    clock.forward(minutes=10)
    await service.tick()
    clock.forward(days=20)
    [notice] = await service.unseen(ANA)
    await service.mark_seen(ANA, notice.id, user_id="ana", client_id="ana-mac")
    clock.forward(days=11)
    await service.tick()
    assert [r.request_key for r in _rows(db, AutomationRecord)] == ["far"]
    [kept] = _rows(db, NoticeRecord)  # visto hace 11 días: cuenta desde que se vio
    assert kept.automation_id is None
    clock.forward(days=20)
    await service.tick()
    assert _rows(db, NoticeRecord) == []


async def test_deleting_the_person_deletes_theirs(service, db, clock):
    await _create(service, key="private")
    await _create(service, owner=None, key="common")
    clock.forward(minutes=10)
    await service.tick()
    with Session(db) as s:
        s.delete(s.get_one(UserRecord, "ana"))
        s.commit()
    [left], [notice] = _rows(db, AutomationRecord), _rows(db, NoticeRecord)
    assert (left.request_key, left.client_id, notice.target_client_id) == ("common", None, None)


async def test_the_text_is_in_no_log_nor_audit(service, db, clock, caplog):
    caplog.set_level(logging.DEBUG)
    row, _ = await _create(service, {"kind": "reminder", "text": SECRET, "in_s": 60})
    clock.forward(minutes=1)
    await service.tick()
    [notice] = await service.unseen(ANA)
    await service.mark_seen(ANA, notice.id, user_id="ana", client_id="ana-mac")
    [event] = _rows(db, AuditEventRecord)
    # Un admin la lee: de algo privado, ni quién ni cuál.
    assert (event.action, event.effect) == ("automations.fired", "allow")
    assert event.resource_id is event.user_id is event.conversation_id is None
    assert SECRET not in event.model_dump_json() and SECRET not in caplog.text
    assert row.id in caplog.text
