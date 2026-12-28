"""Los aparatos del hogar (la tele, Home Assistant) y la conversación del hogar sin nadie concreto detrás
actúan con el rol Miembro TAL COMO LO AJUSTÓ la casa: quitarle «Controlar la casa» a un miembro también
lo frena desde ellos. Sus canales no cambian: siguen conectados, hablando y con sus herramientas;
lo que no pueden es tocar la casa. Y su mensaje, sumado al turno de otro, no hereda lo que ese otro puede."""

from types import SimpleNamespace

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from fogar_gateway.db.models import ClientRecord, MembershipRecord, RoleRecord, UserRecord
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.authz import ACTIONS, Resource, safe_authorize
from fogar_gateway.services.authz.engine import device_actor
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.db_client import DbClient
from fogar_gateway.services.ha import agent_tools, control
from fogar_gateway.services.ha import store as ha_store
from fogar_gateway.services.tools import calls as calls_mod
from fogar_gateway.services.tools import store as tools_store
from fogar_gateway.services.tools.calls import PluginCall, ToolCalls
from fogar_gateway.services.tools.catalog import ToolCatalog
from tests.unit.test_ha_agent_tools import FakeHome, ent

SK = "agent:main:fogar-hogar"
HOGAR = Conversation("hogar", "tele", "main", SK, "default", None, "home", None)
SIN_CASA = '["chat", "house.view"]'
SCOPES_TV = '["conversations:write", "home:control", "tools:provide"]'
SCOPES_HA = '["conversations:write", "home:control", "home:read", "ha:bridge", "home:announce", "tools:provide"]'


def _engine(member_permissions: str | None):
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        s.add(UserRecord(id="u-admin", username="ana", display_name="Ana", password_hash="x"))
        s.add(UserRecord(id="u-mem", username="leo", display_name="Leo", password_hash="x"))
        s.commit()
        s.add(MembershipRecord(user_id="u-admin", home_id="home", role="admin"))
        s.add(MembershipRecord(user_id="u-mem", home_id="home", role="member"))
        if member_permissions is not None:
            s.add(RoleRecord(home_id="home", builtin="member", name="Miembro", permissions=member_permissions))
        s.add(ClientRecord(id="tele", name="Tele", key_hash=hash_key("k-tele"), client_type="tv", scopes=SCOPES_TV))
        s.add(ClientRecord(id="ha", name="HA", key_hash=hash_key("k-ha"), client_type="ha", scopes=SCOPES_HA))
        s.add(ClientRecord(
            id="movil-ana", name="Móvil", key_hash=hash_key("k-ana"), user_id="u-admin",
            scopes='["conversations:write", "home:control"]',
        ))
        s.commit()
    return engine


@pytest.fixture
def adjusted(monkeypatch):
    engine = _engine(SIN_CASA)
    monkeypatch.setattr(tools_store, "get_engine", lambda: engine)
    return engine


@pytest.mark.parametrize("key", ["k-tele", "k-ha"])
async def test_household_device_follows_the_member_role_as_the_home_adjusted_it(key):
    as_before, _ = await DbClient(engine=_engine(None)).get_session(key)
    device, _ = await DbClient(engine=_engine(SIN_CASA)).get_session(key)
    assert as_before.actions is None  # sin ajustar, como siempre
    assert device.actions is not None
    assert "ha.entity.act" not in device.actions
    assert "ha.home.read" in device.actions  # «Ver la casa» sigue
    # Sus canales y sus herramientas no cambian: ni sus scopes ni lo suyo de aparato.
    assert device.scopes == as_before.scopes
    for own in ("conversations.stream", "conversations.write", "tools.catalog.put", "tools.result.post",
                "ha.bridge.connect", "announce.say", "events.read"):
        assert own in device.actions


async def test_without_view_the_house_the_device_neither_reads_it():
    device, _ = await DbClient(engine=_engine('["chat"]')).get_session("k-tele")
    assert device.actions is not None
    assert not {"ha.home.read", "ha.entity.act"} & device.actions


async def test_household_device_cannot_act_but_still_speaks_in_the_home_conversation():
    device, _ = await DbClient(engine=_engine(SIN_CASA)).get_session("k-tele")
    actor = device_actor(device, "ws", "t")
    home = Resource("conversation", "hogar", home_id="home", owner_user_id=None, agent="main")
    assert safe_authorize(actor, ACTIONS["ha.entity.act"]).effect == "deny"
    for speak in ("conversations.write", "conversations.stream", "conversations.read"):
        assert safe_authorize(actor, ACTIONS[speak], home).effect == "allow", speak
    # Hablar sí; decidir lo que pide el agente en la del hogar, no.
    assert safe_authorize(actor, ACTIONS["approvals.resolve"], home).effect == "deny"


def test_speaker_actions_of_the_home_without_a_person_is_the_adjusted_member(adjusted):
    for origin in ("tele", "ha", None):  # un aparato del hogar, o nadie (una tarea, un push)
        actions = tools_store.speaker_actions("home", None, origin)
        assert actions is not None and "ha.entity.act" not in actions, origin
    # Una persona de serie con su móvil, como siempre.
    assert tools_store.speaker_actions("home", None, "movil-ana") is None


def test_a_household_device_that_approved_is_read_again_with_the_member_role_of_now(adjusted):
    """Between approving and running, the home takes «Controlar la casa» from the member."""
    from fogar_gateway.services.authz import Actor

    approved = Actor("unknown", "member", "home", None, "tele", frozenset(), "http", "t", actions=None)
    now = tools_store.actor_now(approved)
    assert now is not None and now.actions is not None and "ha.entity.act" not in now.actions


def test_speaker_actions_of_a_turn_with_a_joined_message_is_the_most_restricted(adjusted):
    actions = tools_store.speaker_actions("home", None, "movil-ana", joined=("tele",))
    assert actions is not None and "ha.entity.act" not in actions


def _calls(monkeypatch, turn) -> tuple[ToolCalls, FakeHome]:
    monkeypatch.setattr(tools_store, "record_call", lambda **kw: None)

    async def no_audit(*a, **kw):
        return None

    monkeypatch.setattr(calls_mod, "audit", no_audit)
    monkeypatch.setattr(control, "audit", no_audit)
    monkeypatch.setattr(control, "audit_required", no_audit)
    monkeypatch.setattr(ha_store, "overrides", lambda home_id: {})
    monkeypatch.setattr(ha_store, "record_action", lambda *a: None)
    home = FakeHome(ent("light.salon", "Salón"))
    catalog = ToolCatalog()
    agent_tools.register(catalog, home)
    index = SimpleNamespace(get=lambda sk: HOGAR if sk == SK else None)

    async def no_grant(*a):
        return None

    calls = ToolCalls(
        catalog, SimpleNamespace(device=lambda cid: None), index,
        turn_of={SK: turn}.get, take_grant=no_grant,
    )
    return calls, home


def _turn(origin, joined=()):
    return SimpleNamespace(
        id="turno", ended=False, by_client_id=origin, run_id="run-1", joined=set(joined), speaker_role=None,
        by_name=None,
    )


async def _act(calls):
    args = {"entity_id": "light.salon", "action": "turn_on"}
    check = await calls.check(PluginCall("p", "ha_act", args, SK, "main", "run-1", "tc-1"))
    result = await calls.handle(PluginCall("p", "ha_act", args, SK, "main", "run-1", "tc-1"))
    return check, result


@pytest.mark.parametrize("origin", ["tele", "ha", None])
async def test_the_agent_does_not_act_on_the_house_for_a_household_device(adjusted, monkeypatch, origin):
    calls, home = _calls(monkeypatch, _turn(origin))
    check, result = await _act(calls)
    assert check.decision == "deny"
    assert not result.ok
    assert home.calls == []


async def test_a_household_message_joined_to_an_admin_turn_does_not_inherit_its_powers(adjusted, monkeypatch):
    calls, home = _calls(monkeypatch, _turn("movil-ana"))
    check, _ = await _act(calls)
    assert check.decision == "allow"  # el turno del móvil de un admin, solo: como siempre
    calls, home = _calls(monkeypatch, _turn("movil-ana", joined=["tele"]))
    check, result = await _act(calls)
    assert check.decision == "deny" and not result.ok
    assert home.calls == []


def test_a_deactivated_persons_tasks_can_do_nothing(adjusted):
    """An OpenClaw task in the private conversation of someone deactivated (no turn behind it)."""
    active = tools_store.speaker_actions("home", "u-mem", None)  # active: the Member role as adjusted
    assert active and "ha.home.read" in active and "ha.entity.act" not in active
    with Session(adjusted) as s:
        s.get(UserRecord, "u-mem").is_active = False
        s.commit()
    assert tools_store.speaker_actions("home", "u-mem", None) == frozenset()
    assert tools_store.speaker_actions("home", "gone", None) == frozenset()
