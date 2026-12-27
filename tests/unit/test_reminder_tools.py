"""`services/reminder_tools.py`: la familia `reminders` del agente sobre el servicio y una BD de
verdad. Solo texto sintético."""

from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from fogar_gateway.db import database
from fogar_gateway.db.models import (
    AutomationRecord,
    ClientRecord,
    ConversationRecord,
    HomeRecord,
    UserRecord,
)
from fogar_gateway.services import reminder_tools as rt
from fogar_gateway.services.authz import Actor
from fogar_gateway.services.authz.permissions import actions_of
from fogar_gateway.services.automations import MAX_ACTIVE, TEXT_MAX, Automations
from fogar_gateway.services.conversations import Conversation, ConversationIndex
from fogar_gateway.services.events import EventHub
from fogar_gateway.services.tools import calls as calls_mod
from fogar_gateway.services.tools import store as tools_store
from fogar_gateway.services.tools.calls import (
    MAX_RESULT_BYTES,
    PluginCall,
    ToolCalls,
    ToolFailure,
    _result_size,
)
from fogar_gateway.services.tools.catalog import (
    CatalogInvalid,
    GatewayCall,
    ToolCatalog,
    parse_catalog,
    validate_args,
)
from fogar_gateway.services.tools.plugin_link import PluginLink
from fogar_gateway.services.tools.policy import decide

ANA = Conversation("c-ana", "ana-mac", "main", "k-ana", "created", None, "home", "ana")
BEA = Conversation("c-bea", "bea-mac", "main", "k-bea", "created", None, "home", "bea")
HOUSE = Conversation("c-casa", "tv", "main", "k-casa", "created", None, "home", None)
OTHER_AGENT = Conversation("c-otro", "tv", "otro", "k-otro", "created", None, "home", None)
DEVICES = {"ana": "ana-mac", "bea": "bea-mac", None: "tv"}


@pytest.fixture
def db(monkeypatch, tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'g.db'}", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    with Session(engine) as s:
        s.get_one(HomeRecord, "home").timezone = "Europe/Madrid"
        for uid in ("ana", "bea"):
            s.add(UserRecord(id=uid, username=uid, display_name=uid, password_hash="h"))
        s.commit()
        for uid, cid in DEVICES.items():
            s.add(ClientRecord(id=cid, name=cid, key_hash=cid, user_id=uid))
        s.commit()
        for c in (ANA, BEA, HOUSE, OTHER_AGENT):
            s.add(ConversationRecord(
                id=c.id, client_id=c.client_id, owner_user_id=c.owner_user_id, agent=c.agent,
                session_key=c.session_key, kind="created"))
        s.commit()
    return engine


@pytest.fixture
def service(db):
    return Automations(EventHub(SimpleNamespace(channels=lambda: [], drop_if_idle=lambda *a: None)))


def call(args: dict, conversation=ANA, call_id: str | None = "t1", run: str | None = "r1"):
    owner = conversation.owner_user_id
    actor = Actor(
        "person" if owner else "unknown", "member", "home", owner, DEVICES[owner], frozenset(),
        "agent", "turno", "main", run,
    )
    return GatewayCall("reminder", args, conversation, actor, None, call_id)


async def listed(service, conversation) -> list[str]:
    return [r["text"] for r in (await rt.list_reminders(service, call({}, conversation)))["reminders"]]


async def test_a_reminder_belongs_to_the_conversation_and_returns_the_local_time(db, service):
    at = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%dT09:00:00")
    out = await rt.set_reminder(service, call({"kind": "reminder", "text": "taller", "at": at}))
    assert (out["at"], out["timezone"], out["text"]) == (at, "Europe/Madrid", "taller")
    with Session(db) as s:
        row = s.exec(select(AutomationRecord)).one()
    assert (row.owner_user_id, row.created_by_user_id, row.client_id, row.conversation_id) == (
        "ana", "ana", "ana-mac", "c-ana")
    assert row.next_at.hour in (7, 8)  # las 9 de Madrid, en UTC


async def test_each_conversation_sees_and_cancels_only_its_own(service):
    ids = {}
    for c in (ANA, BEA, HOUSE, OTHER_AGENT):
        made = await rt.set_reminder(service, call({"kind": "timer", "text": c.id, "in_s": 600}, c))
        ids[c.id] = made["id"]
    for c in (ANA, BEA, HOUSE, OTHER_AGENT):
        assert await listed(service, c) == [c.id]
    for foreign in ("c-bea", "c-casa"):
        with pytest.raises(ToolFailure, match="not_found"):
            await rt.cancel_reminder(service, call({"id": ids[foreign]}, ANA))
    for foreign in ("c-ana", "c-otro"):
        with pytest.raises(ToolFailure, match="not_found"):
            await rt.cancel_reminder(service, call({"id": ids[foreign]}, HOUSE))
    assert await rt.cancel_reminder(service, call({"id": ids["c-ana"]}, ANA)) == {"ok": True}
    assert await listed(service, ANA) == [] and await listed(service, BEA) == ["c-bea"]


async def test_a_retry_of_the_same_call_creates_one(service):
    args = {"kind": "timer", "in_s": 600}
    first = await rt.set_reminder(service, call(args))
    assert (await rt.set_reminder(service, call(args)))["id"] == first["id"]
    # Otro run, otra conversación o sin poder saberlo: es otro encargo.
    for other in (
        call(args, run="r2"), call(args, HOUSE), call(args, run=None), call(args, run=None),
        call(args, call_id=None),
        call({"kind": "timer", "in_s": 1200}),  # el modelo repite el id con otro encargo
    ):
        assert (await rt.set_reminder(service, other))["id"] != first["id"]
    assert len(await listed(service, ANA)) == 6


async def test_a_timer_asked_through_home_assistant_goes_to_the_notice_device(db, service):
    await rt.set_reminder(service, call({"kind": "timer", "in_s": 60}, HOUSE))
    with Session(db) as s:
        s.get_one(ClientRecord, "tv").client_type = "ha"
        s.commit()
    await rt.set_reminder(service, call({"kind": "timer", "in_s": 60}, HOUSE, run="r2"))
    with Session(db) as s:
        rows = s.exec(select(AutomationRecord).order_by(AutomationRecord.created_at)).all()
        assert [row.client_id for row in rows] == ["tv", None]


async def test_the_service_errors_reach_the_agent_as_codes(db, service):
    for args, code in (
        ({"kind": "reminder", "text": "x", "at": "2020-01-01T09:00:00"}, "in_the_past"),
        ({"kind": "reminder", "in_s": 60}, "invalid_automation"),
    ):
        with pytest.raises(ToolFailure, match=code):
            await rt.set_reminder(service, call(args))
    with Session(db) as s:
        s.get_one(HomeRecord, "home").timezone = None
        s.commit()
    at = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%dT09:00:00")
    with pytest.raises(ToolFailure, match="timezone_not_set"):
        await rt.set_reminder(service, call({"kind": "reminder", "text": "x", "at": at}))
    # Un temporizador no necesita zona; la hora sale en UTC y `timezone` lo dice.
    assert (await rt.set_reminder(service, call({"kind": "timer", "in_s": 60})))["timezone"] is None


async def test_a_full_list_fits_in_a_tool_result(service):
    for n in range(MAX_ACTIVE):
        await rt.set_reminder(
            service, call({"kind": "timer", "text": "🍝" * TEXT_MAX, "in_s": 600}, call_id=str(n)))
    out = await rt.list_reminders(service, call({}))
    assert len(out["reminders"]) == MAX_ACTIVE and _result_size(out) <= MAX_RESULT_BYTES


def test_the_family_is_the_gateways_and_its_schemas_take_the_contract():
    catalog = ToolCatalog()
    rt.register(catalog, None)  # type: ignore[arg-type]
    assert {n: catalog.gateway_tool(n).spec.level for n in (
        "reminder_set", "reminder_list", "reminder_cancel")} == {
        "reminder_set": "operate", "reminder_list": "read", "reminder_cancel": "operate"}
    with pytest.raises(CatalogInvalid):
        parse_catalog({"family": "reminders", "tools": []}, {"reminders": frozenset({"reminder_set"})})
    ok = {"kind": "reminder", "text": "x", "at": "2026-12-26T09:00:00", "days": ["mon"]}
    assert validate_args(rt.SET.input_schema, ok)
    for bad in ({"owner": "bea"}, {"conversation": "c-bea"}, {"days": ["lunes"]}, {"in_s": 0}):
        assert not validate_args(rt.SET.input_schema, ok | bad)


def test_the_family_is_only_offered_to_a_plugin_that_knows_it():
    catalog = ToolCatalog()
    rt.register(catalog, None)  # type: ignore[arg-type]
    link = PluginLink(None, None, catalog, ConversationIndex())  # type: ignore[arg-type]
    names = {"reminder_set", "reminder_list", "reminder_cancel"}
    for known, offered in (
        ({"tv": frozenset({"tv_state"})}, set()),  # un plugin anterior
        ({"reminders": frozenset(names)}, names),
    ):
        link._known = known
        assert {t["name"] for t in link._catalog_payload()["tools"]} == offered


async def test_a_call_from_the_plugin_sets_it_for_the_owner_of_the_conversation(
    db, service, monkeypatch
):
    monkeypatch.setattr(tools_store, "record_call", lambda **kw: None)

    async def no_audit(*a, **kw):
        return None

    monkeypatch.setattr(calls_mod, "audit", no_audit)
    catalog = ToolCatalog()
    rt.register(catalog, service)
    index = SimpleNamespace(get={"k-ana": ANA}.get)
    calls = ToolCalls(catalog, SimpleNamespace(device=lambda cid: None), index)
    timer = {"kind": "timer", "in_s": 600}
    for args, ok in ((timer, True), (timer, True), (timer | {"owner": "bea"}, False)):
        result = await calls.handle(
            PluginCall("p-1", "reminder_set", args, "k-ana", "main", "r1", "tc-1"))
        assert result.ok is ok
    with Session(db) as s:
        row = s.exec(select(AutomationRecord)).one()
    # Sin turno abierto no se sabe quién hablaba: el creador queda vacío, no se copia del dueño.
    assert (row.owner_user_id, row.created_by_user_id) == ("ana", None)


async def test_a_custom_role_needs_the_automations_actions(service):
    """`actions` es la lista de un rol propio; `None`, un rol de serie: por nivel, y puede."""
    timer = {"kind": "timer", "in_s": 600}

    def as_role(args: dict, actions: set[str] | None):
        made = call(args)
        allowed = None if actions is None else frozenset(actions)
        return replace(made, actor=replace(made.actor, actions=allowed))

    tools = {"tools.call.read", "tools.call.operate"}
    row = await rt.set_reminder(service, as_role(timer, None))
    reads = tools | {"automations.read"}
    assert len((await rt.list_reminders(service, as_role({}, reads)))["reminders"]) == 1
    for handler, args, actions in (
        (rt.set_reminder, timer, reads),
        (rt.cancel_reminder, {"id": row["id"]}, reads),
        (rt.list_reminders, {}, tools),
    ):
        with pytest.raises(ToolFailure, match="not_allowed"):
            await handler(service, as_role(args, actions))
    assert await rt.cancel_reminder(service, as_role({"id": row["id"]}, {"automations.write"}))


def test_a_role_with_only_the_chat_may_use_them_and_one_with_only_the_house_may_not():
    catalog = ToolCatalog()
    rt.register(catalog, None)  # type: ignore[arg-type]
    for permissions, effect in (({"chat"}, "allow"), ({"house.view", "house.control"}, "deny")):
        actor = replace(call({}).actor, actions=actions_of(permissions))
        for name in ("reminder_set", "reminder_list", "reminder_cancel"):
            provider, tool, _ = catalog.provider_of(name, 0.0)
            assert decide(ANA, provider, tool, actor).effect == effect
        house = replace(provider, family="ha")  # la casa sigue pidiendo su permiso
        assert decide(ANA, house, tool, actor).effect == "deny"


ORDER = {"kind": "order", "name": "Correo", "text": "mira el correo", "every_h": 6}


async def test_the_agent_sets_changes_and_pauses_an_order_and_sees_what_it_chose(service):
    made = await rt.set_reminder(service, call({**ORDER, "options": {"voice": "short"}}))
    assert made["options"] == {
        "notify": "always", "voice": "short", "card": "auto", "permission": "wait", "chat": "same",
    }
    assert (made["name"], made["every_h"], made["status"]) == ("Correo", 6, "active")
    changed = await rt.set_reminder(
        service, call({"kind": "order", "id": made["id"], "options": {"notify": "news"}, "paused": True}))
    assert changed["options"]["voice"] == "short" and changed["options"]["notify"] == "news"
    assert changed["status"] == "paused"
    assert [r["id"] for r in (await rt.list_reminders(service, call({})))["reminders"]] == [made["id"]]
    for args, conversation, code in (
        ({"kind": "order", "id": made["id"], "name": "x"}, BEA, "automation_not_found"),
        ({"kind": "reminder", "id": made["id"], "text": "x"}, ANA, "invalid_automation"),
        # Otro agente de la misma persona no reescribe lo que este hará solo.
        ({"kind": "order", "id": made["id"], "text": "x"}, replace(ANA, agent="otro"), "automation_not_found"),
        (ORDER, HOUSE, "private_only"),
    ):
        with pytest.raises(ToolFailure, match=code):
            await rt.set_reminder(service, call(args, conversation))
    assert await rt.cancel_reminder(service, call({"id": made["id"]})) == {"ok": True}


async def test_while_an_order_runs_the_agent_makes_and_cancels_nothing(service):
    made = await rt.set_reminder(service, call(ORDER))
    service.busy_chats.add(ANA.id)
    for run in (rt.set_reminder(service, call({"kind": "timer", "in_s": 60}, call_id="t2")),
                rt.cancel_reminder(service, call({"id": made["id"]}))):
        with pytest.raises(ToolFailure, match="not_during_an_order"):
            await run
    assert len((await rt.list_reminders(service, call({})))["reminders"]) == 1
    service.busy_chats.clear()
    assert await rt.cancel_reminder(service, call({"id": made["id"]})) == {"ok": True}


def test_the_schema_refuses_an_option_that_does_not_exist():
    assert validate_args(rt.SET.input_schema, {**ORDER, "options": {"voice": "full"}})
    for options in ({"voice": "loud"}, {"permissions": "all"}):
        assert not validate_args(rt.SET.input_schema, {**ORDER, "options": options})
