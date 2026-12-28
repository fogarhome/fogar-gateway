"""Encargos programados (`services/orders.py`): el servicio y la BD de verdad, un canal de mentira que
contesta lo que se le diga y un reloj a mano. Solo texto sintético."""

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import (
    AuditEventRecord,
    AutomationRecord,
    AutomationRunRecord,
    ClientRecord,
    MembershipRecord,
    NoticeRecord,
    UserRecord,
)
from fogar_gateway.services import automations as au
from fogar_gateway.services import orders as od
from fogar_gateway.services.channel import ChannelToken, ChannelToolCall, ExclusiveOutcome
from fogar_gateway.services.conversations import ConversationService
from fogar_gateway.services.db_client import db_client
from tests.fakes.bridge import wait_until
from tests.unit.test_automations import (  # noqa: F401
    SECRET,
    START,
    _kinds,
    _open,
    _rows,
    clock,
    db,
    hub,
    service,
)

ANA = au.Viewer("home", frozenset({"ana"}))
BEA = au.Viewer("home", frozenset({"bea"}))


class Agent:
    """El canal de todas las conversaciones: apunta lo que recibe y contesta `script(sink)`."""

    def __init__(self):
        self.sent, self.cut, self.approvals = [], [], []
        self.free = asyncio.Event()  # el chat, sin otro turno en marcha
        self.free.set()

    async def script(self, sink):
        sink(ChannelToken("Hecho."))
        return ExclusiveOutcome()

    def get_or_create(self, chat):
        async def send_exclusive(text, *, by_client_id, by_name, sink, on_accepted, on_sending):
            await self.free.wait()
            on_sending()
            self.sent.append((chat.id, by_client_id, text))
            try:
                await on_accepted()
                return await self.script(sink)
            except asyncio.CancelledError:
                self.cut.append(chat.id)
                raise

        return SimpleNamespace(send_exclusive=send_exclusive)

    def pending_for(self, conversation_id):
        return self.approvals

    def asks(self, expires_in_s):
        self.approvals = [SimpleNamespace(expires_at_ms=expires_in_s * 1000, answering=False)]


@pytest.fixture
def agent():
    return Agent()


@pytest.fixture
def orders(service, agent, monkeypatch):  # noqa: F811
    monkeypatch.setattr(od, "TICK_S", 0.01)
    monkeypatch.setattr(od, "POLL_S", 0.02)
    link = SimpleNamespace(up=True, offered=0)

    async def tools_sent():
        link.offered += 1

    orders = od.Orders(
        service, agent, ConversationService(), agent, revalidate=db_client.revalidate,
        connected=lambda: link.up, tools_sent=tools_sent, now_ms=lambda: 0,
    )
    orders.link = link
    return orders


@asynccontextmanager
async def running(orders):
    task = asyncio.create_task(orders.run())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.wait({task})
        await orders.aclose()


async def _order(service, *, client="ana-mac", owner="ana", key="k1", **fields):  # noqa: F811
    return (await service.create(
        {"kind": "order", "name": "Correo", "text": SECRET, "in_s": 60, **fields}, home_id="home",
        owner_user_id=owner, created_by_user_id=owner, client_id=client, conversation_id=None,
        request_key=key, agent="demo",
    ))[0]


def _runs(db):  # noqa: F811
    return [(r.status, r.error) for r in _rows(db, AutomationRunRecord)]


async def _due(service, clock, **kw):  # noqa: F811
    clock.forward(**(kw or {"seconds": 61}))
    await service.tick()


async def _until(db, *status):  # noqa: F811
    await wait_until(lambda: [s for s, _ in _runs(db)] == list(status), timeout=10)


# -- crear y cambiar --------------------------------------------------------------------


async def test_an_order_carries_its_options_and_says_the_defaults(service):  # noqa: F811
    row = await _order(service, options={"voice": "full"}, in_s=None, every_h=6)
    view = au.view_automation(row, "ana-mac")
    assert view["options"] == {
        "notify": "always", "voice": "full", "card": "auto", "permission": "wait", "chat": "same",
    }
    assert view["every_h"] == 6 and view["next_at"] == "2026-12-26T00:00:00Z"
    assert view["status"] == "active" and view["run"] is None and view["local_time"] is None


@pytest.mark.parametrize("fields", [
    {"name": None}, {"text": None}, {"name": "x" * 81}, {"text": "x" * 2001},
    {"options": {"voice": "loud"}}, {"options": {"permissions": "all"}}, {"options": []},
    {"options": {"voice": ["none"]}},
    {"in_s": None, "every_h": 0}, {"in_s": None, "every_h": True}, {"in_s": None, "every_h": 0.5},
    {"every_h": 2}, {"in_s": None}, {"conversation": "x"}, {"paused": True},
])
async def test_what_an_order_does_not_admit(service, fields):  # noqa: F811
    with pytest.raises(au.AutomationError, match="invalid_automation"):
        await _order(service, **fields)


@pytest.mark.parametrize(("client", "owner"), [("tv", None), ("tv", "ana"), ("bea-mac", "ana"), (None, "ana")])
async def test_an_order_is_only_of_a_person_from_a_device_of_theirs(service, client, owner):  # noqa: F811
    with pytest.raises(au.AutomationError, match="private_only"):
        await _order(service, client=client, owner=owner)


async def test_ten_orders_per_person_counting_the_paused(service, monkeypatch):  # noqa: F811
    monkeypatch.setattr(au, "MAX_ORDERS", 2)
    first = await _order(service)
    await service.change_order(ANA, first.id, {"paused": True}, "ana-mac")
    await _order(service, key="k2")
    with pytest.raises(au.AutomationError, match="orders_limit"):
        await _order(service, key="k3")
    await _order(service, key="k3", owner="bea", client="bea-mac")


async def test_change_only_what_is_named_and_from_another_device(service, db):  # noqa: F811
    row = await _order(service, options={"voice": "short"})
    changed = await service.change_order(ANA, row.id, {"options": {"card": "sticky"}}, "ana-phone")
    assert (changed.text, changed.next_at) == (SECRET, row.next_at)
    assert changed.options["voice"] == "short" and changed.options["card"] == "sticky"
    assert changed.client_id == "ana-phone"
    moved = await service.change_order(ANA, row.id, {"at": "2026-12-26T09:00:00", "days": ["sat"]}, "ana-mac")
    assert moved.days == ("sat",) and moved.next_at.isoformat() == "2026-12-26T08:00:00+00:00"
    kept = await service.change_order(ANA, row.id, {"name": "Otro"}, "ana-mac")
    assert (kept.name, kept.days, kept.next_at) == ("Otro", moved.days, moved.next_at)


@pytest.mark.parametrize("changes", [{}, {"kind": "timer"}, {"paused": "yes"}, {"paused": None}, {"name": None},
                                     {"days": ["mon"]}, {"options": None}, {"agent": "otro"}])
async def test_what_a_change_does_not_admit(service, changes):  # noqa: F811
    row = await _order(service)
    with pytest.raises(au.AutomationError, match="invalid_automation"):
        await service.change_order(ANA, row.id, changes, "ana-mac")


async def test_nobody_else_touches_it(service, orders):  # noqa: F811
    row = await _order(service)
    reminder = await service.create(
        {"kind": "reminder", "text": "x", "in_s": 60}, home_id="home", owner_user_id="ana",
        created_by_user_id="ana", client_id="ana-mac", conversation_id=None, request_key="r")
    for viewer, id in ((BEA, row.id), (ANA, reminder[0].id), (ANA, "nada")):
        for call in (service.change_order(viewer, id, {"name": "x"}, "bea-mac"),
                     orders.run_now(viewer, id, "bea-mac"), orders.resume(viewer, id, "bea-mac")):
            with pytest.raises(au.AutomationError, match="automation_not_found"):
                await call


async def test_a_paused_one_does_not_fire_and_resuming_looks_ahead(service, db, clock):  # noqa: F811
    row = await _order(service, in_s=None, every_h=2)
    await service.change_order(ANA, row.id, {"paused": True}, "ana-mac")
    await _due(service, clock, hours=9)
    assert _runs(db) == []
    back = await service.change_order(ANA, row.id, {"paused": False}, "ana-mac")
    assert back.status == "active" and back.next_at == START + timedelta(hours=11)
    once = await _order(service, key="k2")
    await service.change_order(ANA, once.id, {"paused": True}, "ana-mac")
    clock.forward(hours=1)
    with pytest.raises(au.AutomationError, match="in_the_past"):
        await service.change_order(ANA, once.id, {"paused": False}, "ana-mac")


# -- lanzar y acabar --------------------------------------------------------------------


async def test_it_runs_as_its_person_and_leaves_the_notice(service, orders, agent, db, hub, clock):  # noqa: F811
    mac, tv, bea = _open(hub, "ana-mac", "ana"), _open(hub, "tv"), _open(hub, "bea-mac", "bea")
    row = await _order(service, in_s=None, every_h=1)
    async with running(orders):
        await _due(service, clock, hours=1)
        await _until(db, "done")
        await wait_until(lambda: "notice" in _kinds(mac), timeout=10)  # se reparte tras guardarlo
    chat, client, text = agent.sent[0]
    assert client == "ana-mac" and SECRET in text and orders.link.offered == 1
    [notice] = await service.unseen(ANA)
    view = au.view_notice(notice, "ana-mac")
    assert (view["kind"], view["text"], view["outcome"], view["card"]) == ("order", "Correo", "done", "auto")
    assert view["conversation"] == chat and view["ring"] is False and view["automation_id"] == row.id
    assert _kinds(tv) == [] and _kinds(bea) == []
    [listed] = await service.list_active(ANA)
    assert listed.chat_id == chat and listed.run.status == "done" and listed.next_at == clock() + timedelta(hours=1)


@pytest.mark.parametrize(("option", "chats"), [("same", 1), ("new", 2)])
async def test_one_chat_or_one_for_each(service, orders, agent, db, clock, option, chats):  # noqa: F811
    await _order(service, in_s=None, every_h=1, options={"chat": option})
    async with running(orders):
        await _due(service, clock, hours=1)
        await _until(db, "done")
        await _due(service, clock, hours=1)
        await _until(db, "done", "done")
    assert len({chat for chat, *_ in agent.sent}) == chats


@pytest.mark.parametrize("resumed", [False, True])
async def test_a_chat_being_deleted_is_not_used_again(service, orders, agent, db, clock, resumed):  # noqa: F811
    """Ni para repetirlo ni para continuar uno que esperaba permiso: en otro chat, y con todo el encargo."""
    row = await _order(service, in_s=None, every_h=1)
    async with running(orders):
        await _due(service, clock, hours=1)
        await _until(db, "done")
        chat = agent.sent[0][0]
        index = orders._conversations.index
        index.seal((await orders._conversations.get(chat)).session_key)
        if resumed:
            with Session(db) as s:
                run = s.exec(select(AutomationRunRecord)).one()
                run.status = "waiting"
                s.commit()
            await orders.resume(ANA, row.id, "ana-mac")
            await wait_until(lambda: len(agent.sent) == 2, timeout=10)
        else:
            await _due(service, clock, hours=1)
            await _until(db, "done", "done")
    assert agent.sent[1][0] != chat and SECRET in agent.sent[1][2]


@pytest.mark.parametrize(("said", "notices"), [
    ([ChannelToken("Miro el correo. "), ChannelToolCall(None), ChannelToken("Sin novedades.\n")], 0),
    ([ChannelToken("Hay una factura. Lo demás, sin novedades.")], 1),
    ([ChannelToken("Sin novedades. Aunque la caldera falla.")], 1),
    ([], 1),
])
async def test_only_if_there_is_news(service, orders, agent, db, clock, said, notices):  # noqa: F811
    async def script(sink):
        for event in said:
            sink(event)
        return ExclusiveOutcome()

    agent.script = script
    await _order(service, options={"notify": "news"})
    async with running(orders):
        await _due(service, clock)
        await _until(db, "done")
    assert len(await service.unseen(ANA)) == notices


@pytest.mark.parametrize(("voice", "said"), [("none", None), ("short", "Correo: ya está"), ("full", "Hecho.")])
async def test_the_voice_it_was_given(service, orders, db, clock, voice, said):  # noqa: F811
    await _order(service, options={"voice": voice})
    async with running(orders):
        await _due(service, clock)
        await _until(db, "done")
    phone = await service.to_speak(ANA, "ana-phone")
    assert [au.spoken_text(n) for n in phone] == ([said] if said else [])
    if phone:  # dicho, pero sigue sin ver
        await service.said(phone[0].id)
        assert await service.to_speak(ANA, "ana-phone") == []
        assert len(await service.unseen(ANA)) == 1


@pytest.mark.parametrize(("outcome", "status"), [
    (ExclusiveOutcome(error="orchestrator_disconnected"), "unconfirmed"),
    (ExclusiveOutcome(error="turn_timeout"), "unconfirmed"),
    (ExclusiveOutcome(error="orchestrator_error"), "failed"),
    (ExclusiveOutcome(cut=True), "failed"),
])
async def test_what_goes_wrong_is_said_and_never_repeated(
    service, orders, agent, db, clock, outcome, status  # noqa: F811
):
    async def script(sink):
        return outcome

    agent.script = script
    await _order(service)
    async with running(orders):
        await _due(service, clock)
        await _until(db, status)
        await asyncio.sleep(0.1)
    assert len(agent.sent) == 1
    assert [n.outcome for n in await service.unseen(ANA)] == [status]


async def test_a_restart_half_way_does_not_repeat_it(service, orders, agent, db, clock):  # noqa: F811
    async def forever(sink):
        await asyncio.Event().wait()

    agent.script = forever
    await _order(service)
    async with running(orders):
        await _due(service, clock)
        await wait_until(lambda: agent.sent, timeout=10)
    assert _runs(db) == [("running", None)]  # el apagado no lo da por acabado
    async with running(orders):
        await _until(db, "unconfirmed")
        await asyncio.sleep(0.05)
    assert len(agent.sent) == 1 and (await service.unseen(ANA))[0].outcome == "unconfirmed"


async def test_a_long_one_delays_neither_timers_nor_the_others(service, orders, agent, db, clock):  # noqa: F811
    gate = asyncio.Event()

    async def slow(sink):
        await gate.wait()
        return ExclusiveOutcome()

    agent.script = slow
    for n in range(3):
        await _order(service, key=f"k{n}")
    async with running(orders):
        await _due(service, clock)
        await wait_until(lambda: len(agent.sent) == 2, timeout=10)
        await service.create({"kind": "timer", "in_s": 5}, home_id="home", owner_user_id="ana",
                             created_by_user_id="ana", client_id="ana-mac", conversation_id=None, request_key="t")
        await _due(service, clock, seconds=6)
        assert [n.kind for n in await service.unseen(ANA)] == ["timer"]
        assert len(agent.sent) == 2  # dos a la vez como mucho
        gate.set()
        await _until(db, "done", "done", "done")


async def test_the_next_hour_does_not_pile_up_on_one_still_going(service, orders, agent, db, clock):  # noqa: F811
    agent.script = lambda sink: asyncio.Event().wait()
    await _order(service, in_s=None, every_h=1)
    async with running(orders):
        await _due(service, clock, hours=1)
        await _until(db, "running")
        await _due(service, clock, hours=1)
        await asyncio.sleep(0.05)
        assert _runs(db) == [("running", None)]


async def test_too_long_is_cut_without_counting_what_it_waited(service, orders, agent, db, clock, monkeypatch):  # noqa: F811
    monkeypatch.setattr(od, "RUN_MAX_S", 0.15)
    agent.script = lambda sink: asyncio.Event().wait()
    agent.asks(expires_in_s=600)
    await _order(service)
    async with running(orders):
        await _due(service, clock)
        await wait_until(lambda: agent.sent, timeout=10)
        await asyncio.sleep(0.3)
        assert _runs(db) == [("running", None)]
        agent.approvals = []
        await _until(db, "failed")
    assert _runs(db) == [("failed", "too_long")] and len(agent.cut) == 1


async def test_with_openclaw_down_it_waits_until_the_next_time(service, orders, agent, db, clock):  # noqa: F811
    orders.link.up = False
    await _order(service, in_s=None, every_h=1)
    async with running(orders):
        await _due(service, clock, hours=1)
        await asyncio.sleep(0.05)
        assert _runs(db) == [("pending", None)] and agent.sent == []
        clock.forward(hours=1)
        await _until(db, "failed")
        assert _runs(db) == [("failed", "not_started")]
        orders.link.up = True
        await service.tick()
        await _until(db, "failed", "done")


async def test_the_clock_first_still_gives_the_next_time_its_run(service, orders, agent, db, clock):  # noqa: F811
    await _order(service, in_s=None, every_h=1)
    for _ in range(3):  # OpenClaw caído y nadie barriendo: el reloj va primero
        await _due(service, clock, hours=1)
    assert _runs(db) == [("failed", "not_started")] * 2 + [("pending", None)]
    assert [n.outcome for n in await service.unseen(ANA)] == ["failed"]
    async with running(orders):
        await _until(db, "failed", "failed", "done")


async def test_one_whose_end_could_not_be_saved_does_not_block_the_order(
    service, orders, agent, db, clock, monkeypatch  # noqa: F811
):
    real, broken = od._end, [2]

    def flaky(*args):
        if broken[0]:
            broken[0] -= 1
            raise OSError
        return real(*args)

    monkeypatch.setattr(od, "_end", flaky)
    await _order(service, in_s=None, every_h=1)
    async with running(orders):
        await _due(service, clock, hours=1)
        await _until(db, "unconfirmed")
    assert len(agent.sent) == 1


async def test_after_being_off_only_the_last_one_runs(service, orders, agent, db, clock):  # noqa: F811
    await _order(service, in_s=None, every_h=2)
    await _due(service, clock, hours=7)
    async with running(orders):
        await _until(db, "done")
    assert _rows(db, AutomationRunRecord)[0].due_at.replace(tzinfo=None) == (START + timedelta(hours=6)).replace(tzinfo=None)


async def test_the_daily_cap_is_of_the_person_and_is_said(service, orders, db, clock, monkeypatch):  # noqa: F811
    monkeypatch.setattr(au, "MAX_RUNS_DAY", 1)
    row = await _order(service, in_s=None, every_h=1)
    await _order(service, key="b", owner="bea", client="bea-mac", in_s=None, every_h=1)
    async with running(orders):
        await _due(service, clock, hours=1)
        await _until(db, "done", "done")
        await _due(service, clock, hours=1)
        [said] = await service.unseen(ANA)
        await _due(service, clock, hours=1)  # una vez al día, no cada hora
        assert [n.id for n in await service.unseen(ANA)] == [said.id]
    assert len(_runs(db)) == 2
    assert [n.outcome for n in await service.unseen(ANA)] == ["limit"]
    with pytest.raises(au.AutomationError, match="runs_limit"):
        await orders.run_now(ANA, row.id, "ana-mac")


async def test_run_now_keeps_the_schedule(service, orders, agent, db, clock):  # noqa: F811
    row = await _order(service, in_s=None, every_h=3)
    agent.script = lambda sink: asyncio.Event().wait()
    async with running(orders):
        after = await orders.run_now(ANA, row.id, "ana-phone")
        assert after.next_at == row.next_at and after.run.status == "pending"
        await _until(db, "running")
        with pytest.raises(au.AutomationError, match="order_running"):
            await orders.run_now(ANA, row.id, "ana-phone")
        await wait_until(lambda: agent.sent, timeout=10)  # «running» se guarda antes de enviar
    assert agent.sent[0][1] == "ana-phone"


async def test_cancel_cuts_the_one_going_and_says_nothing(service, orders, agent, db, clock):  # noqa: F811
    agent.script = lambda sink: asyncio.Event().wait()
    row = await _order(service)
    async with running(orders):
        await _due(service, clock)
        await wait_until(lambda: agent.sent, timeout=10)
        assert [a.id for a in await service.list_active(ANA)] == [row.id]  # la de una vez sigue a la vista
        assert await service.cancel(ANA, row.id)
        await wait_until(lambda: agent.cut, timeout=10)
        await asyncio.sleep(0.03)
    assert _runs(db) == [("failed", "cancelled")]
    assert await service.unseen(ANA) == [] and await service.list_active(ANA) == []
    assert service.busy_chats == set()


# -- permisos de su persona -------------------------------------------------------------


def _off(s):
    s.get_one(UserRecord, "ana").is_active = False


def _device_off(s):
    s.get_one(ClientRecord, "ana-mac").is_active = False


def _agents(s):
    s.get_one(MembershipRecord, ("ana", "home")).allowed_agents = '["otro"]'


def _read_only(s):
    s.get_one(ClientRecord, "ana-mac").scopes = '["conversations:read"]'


@pytest.mark.parametrize(("lose", "reason"), [
    (_off, "device_gone"), (_device_off, "device_gone"), (_agents, "agent_not_allowed"),
    (_read_only, "not_allowed"),
])
async def test_without_access_it_pauses_and_nothing_is_sent(service, orders, agent, db, clock, lose, reason):  # noqa: F811
    row = await _order(service, in_s=None, every_h=1)
    with Session(db) as s:
        lose(s)
        s.commit()
    async with running(orders):
        await _due(service, clock, hours=1)
        await _until(db, "failed")
    assert agent.sent == []
    with Session(db) as s:
        saved = s.get_one(AutomationRecord, row.id)
        assert (saved.status, saved.pause_reason) == ("paused", reason)
        assert [n.outcome for n in s.exec(select(NoticeRecord)).all()] == ["paused"]


async def test_an_agent_not_ready_yet_waits_instead_of_pausing(service, orders, agent, db, clock, monkeypatch):  # noqa: F811
    waiting = [True]
    monkeypatch.setattr(od, "_agent_waiting", lambda user_id, agent: waiting[0])
    row = await _order(service, in_s=None, every_h=1)
    with Session(db) as s:
        _agents(s)
        s.commit()
    async with running(orders):
        await _due(service, clock, hours=1)
        await asyncio.sleep(0.1)
        assert _runs(db) == [("pending", None)] and agent.sent == []
        with Session(db) as s:
            assert s.get_one(AutomationRecord, row.id).status == "active"
            s.get_one(MembershipRecord, ("ana", "home")).allowed_agents = None
            s.commit()
        waiting[0] = False
        await _until(db, "done")


async def test_agents_not_ready_do_not_take_the_place_of_others(service, orders, agent, db, clock, monkeypatch):  # noqa: F811
    monkeypatch.setattr(od, "_agent_waiting", lambda user_id, agent: user_id == "ana")
    for key in ("k1", "k2"):
        await _order(service, key=key, in_s=30)
    await _order(service, key="k3", owner="bea", client="bea-mac")
    async with running(orders):
        await _due(service, clock)
        await wait_until(lambda: ("done", None) in _runs(db), timeout=10)
    assert [client for _, client, _ in agent.sent] == ["bea-mac"]
    assert sorted(s for s, _ in _runs(db)) == ["done", "pending", "pending"]


async def test_another_turn_of_its_chat_is_not_its_own(service, orders, agent, db, clock):  # noqa: F811
    agent.free.clear()
    agent.asks(expires_in_s=4)  # del turno que tiene el chat ocupado
    await _order(service)
    async with running(orders):
        await _due(service, clock)
        await _until(db, "running")
        await asyncio.sleep(0.1)
        assert _runs(db) == [("running", None)] and service.busy_chats == set()
        agent.approvals = []
        agent.free.set()
        await _until(db, "done")


async def test_one_that_never_left_is_not_half_done(service, orders, agent, db, clock, monkeypatch):  # noqa: F811
    async def busy(*args, **kwargs):
        return ExclusiveOutcome(error="turn_timeout")

    monkeypatch.setattr(agent, "get_or_create", lambda chat: SimpleNamespace(send_exclusive=busy))
    await _order(service)
    async with running(orders):
        await _due(service, clock)
        await _until(db, "failed")
    assert _runs(db) == [("failed", "not_started")]


async def test_losing_access_half_way_cuts_and_pauses(service, orders, agent, db, clock):  # noqa: F811
    seen = []

    async def script(sink):
        seen.append(set(service.busy_chats))
        await asyncio.Event().wait()

    agent.script = script
    row = await _order(service, in_s=None, every_h=1)
    async with running(orders):
        await _due(service, clock, hours=1)
        await wait_until(lambda: seen, timeout=10)
        assert seen == [{agent.sent[0][0]}]  # mientras trabaja, no toca automatismos
        with Session(db) as s:
            s.get_one(UserRecord, "ana").is_active = False
            s.commit()
        await _until(db, "failed")
    assert len(agent.cut) == 1
    with Session(db) as s:
        assert s.get_one(AutomationRecord, row.id).status == "paused"


async def test_cancelling_wins_over_ending(service, orders, agent, db, clock):  # noqa: F811
    row = await _order(service)
    await _due(service, clock)
    assert await service.cancel(ANA, row.id)
    before = _runs(db)
    [run] = _rows(db, AutomationRunRecord)
    await orders._end(run.id, "done", None, was="pending")
    assert _runs(db) == before and await service.unseen(ANA) == []


# -- esperar permiso --------------------------------------------------------------------


async def _waiting(service, orders, agent, db, clock, **options):  # noqa: F811
    agent.script = lambda sink: asyncio.Event().wait()
    agent.asks(expires_in_s=4)
    row = await _order(service, in_s=None, every_h=6, options=options)
    await _due(service, clock, hours=6)
    return row


async def test_it_stops_before_the_permission_expires_and_continues_on_demand(
    service, orders, agent, db, clock  # noqa: F811
):
    async with running(orders):
        row = await _waiting(service, orders, agent, db, clock)
        await _until(db, "waiting")
        assert len(agent.cut) == 1
        [notice] = await service.unseen(ANA)
        assert notice.outcome == "waiting"
        await _due(service, clock, hours=6)  # mientras espera, no se lanza otra
        assert len(_runs(db)) == 1
        agent.approvals, agent.script = [], Agent.script.__get__(agent)
        await orders.resume(ANA, row.id, "ana-phone")
        assert await service.unseen(ANA) == [] or (await service.unseen(ANA))[0].id != notice.id
        await _until(db, "done")
        with pytest.raises(au.AutomationError, match="order_not_waiting"):
            await orders.resume(ANA, row.id, "ana-phone")
    (chat, *_), (again, client, text) = agent.sent
    assert again == chat and client == "ana-phone" and "Continúa" in text
    assert [n.outcome for n in await service.unseen(ANA)] == ["done"]


async def test_skip_lets_the_agent_go_on(service, orders, agent, db, clock):  # noqa: F811
    async with running(orders):
        await _waiting(service, orders, agent, db, clock, permission="skip")
        await wait_until(lambda: agent.sent, timeout=10)
        await asyncio.sleep(0.1)
        assert _runs(db) == [("running", None)] and "sáltatelo" in agent.sent[0][2]


async def test_one_being_answered_right_now_is_not_cut(service, orders, agent, db, clock):  # noqa: F811
    async with running(orders):
        agent.approvals = [SimpleNamespace(expires_at_ms=4000, answering=True)]
        agent.script = lambda sink: asyncio.Event().wait()
        await _order(service)
        await _due(service, clock)
        await wait_until(lambda: agent.sent, timeout=10)
        await asyncio.sleep(0.1)
        assert _runs(db) == [("running", None)]


async def test_a_day_without_an_answer_ends_it_and_the_schedule_goes_on(service, orders, agent, db, clock):  # noqa: F811
    async with running(orders):
        await _waiting(service, orders, agent, db, clock)
        await _until(db, "waiting")
        clock.forward(hours=25)
        await _until(db, "failed")
        assert _runs(db) == [("failed", "permission_timeout")]
        assert [n.outcome for n in await service.unseen(ANA)] == ["failed"]
        agent.approvals, agent.script = [], Agent.script.__get__(agent)
        await service.tick()
        await _until(db, "failed", "done")


async def test_dismissing_the_notice_closes_it_and_cancelling_removes_it(service, orders, agent, db, clock):  # noqa: F811
    async with running(orders):
        row = await _waiting(service, orders, agent, db, clock)
        await _until(db, "waiting")
        [notice] = await service.unseen(ANA)
        assert await service.mark_seen(ANA, notice.id, user_id="ana", client_id="ana-mac")
        assert _runs(db) == [("failed", "dismissed")]
        await _due(service, clock, hours=6)
        await _until(db, "failed", "waiting")
        assert await service.cancel(ANA, row.id)
        assert await service.unseen(ANA) == []


# -- lo demás ---------------------------------------------------------------------------


async def test_snoozing_its_notice_makes_a_reminder(service, orders, agent, db, clock):  # noqa: F811
    await _order(service)
    async with running(orders):
        await _due(service, clock)
        await _until(db, "done")
        [notice] = await service.unseen(ANA)
        later, _ = await service.snooze(ANA, notice.id, 600, user_id="ana", client_id="ana-mac", request_key="s")
        assert (later.kind, later.text) == ("reminder", "Correo")
        await _due(service, clock, seconds=601)
    assert len(agent.sent) == 1


async def test_snoozing_the_one_that_asks_gives_that_run_up(service, orders, agent, db, clock):  # noqa: F811
    async with running(orders):
        await _waiting(service, orders, agent, db, clock)
        await _until(db, "waiting")
        [notice] = await service.unseen(ANA)
        await service.snooze(ANA, notice.id, 600, user_id="ana", client_id="ana-mac", request_key="s")
        assert _runs(db) == [("failed", "dismissed")]


async def test_no_text_nor_result_in_logs_or_audit(service, orders, agent, db, clock, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)

    async def script(sink):
        sink(ChannelToken("resultado-" + SECRET))
        raise RuntimeError(SECRET)

    agent.script = script
    await _order(service, name="nombre-" + SECRET, options={"voice": "full"})
    async with running(orders):
        await _due(service, clock)
        await _until(db, "unconfirmed")
    assert SECRET not in caplog.text
    with Session(db) as s:
        assert all(SECRET not in str(e.model_dump()) for e in s.exec(select(AuditEventRecord)).all())
