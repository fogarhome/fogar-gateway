"""Qué agentes usa cada persona: lo que un límite de agentes deja leer, abrir y escribir (HTTP,
WebSocket, `/v1` y aprobaciones), quién puede cambiarlo y cuándo se nota."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from sqlmodel import Session, select
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from fogar_gateway.db.models import AuditEventRecord, ClientRecord, MembershipRecord
from fogar_gateway.services.approvals import Approvals
from fogar_gateway.services.db_client import db_client
from tests.integration.conftest import ISOLATED_CONFIG, chose_her_own
from tests.integration.test_approval_routes import CHAT, _ask, _conversation, _device
from tests.integration.test_auth import _add_user
from tests.unit.test_approvals import OpenClaw

PW = "contraseña larga"
ADMIN = [*CHAT, "home:read", "home:admin"]


def _set(db_engine, model, key, agents: list[str] | str | None) -> None:
    with Session(db_engine) as s:
        rec = s.get(model, key)
        rec.allowed_agents = json.dumps(agents) if isinstance(agents, list) else agents
        s.add(rec)
        s.commit()


def _limit_device(db_engine, client_id: str, agents) -> None:
    _set(db_engine, ClientRecord, client_id, agents)


def _limit_person(db_engine, user_id: str, agents) -> None:
    _set(db_engine, MembershipRecord, (user_id, "home"), agents)


class World(dict):
    __getattr__ = dict.__getitem__


@pytest.fixture
def world(client, db_engine, mock_orchestrator):
    """Conversaciones del agente `main`: una común, una de Ana y una de Sito."""
    ids = {n: _add_user(db_engine, n, r) for n, r in
           (("sito", "owner"), ("ana", "member"), ("admi", "admin"))}
    w = World(
        ids=ids,
        salon=_device(db_engine, "salon", CHAT, None),
        ana=_device(db_engine, "ana", CHAT, ids["ana"]),
        sito=_device(db_engine, "sito", ADMIN, ids["sito"]),
        admi=_device(db_engine, "admi", ADMIN, ids["admi"]),
    )
    for cid, device, owner in (("comun", "salon", None), ("de-ana", "ana", ids["ana"]),
                               ("de-sito", "sito", ids["sito"])):
        w[cid] = _conversation(db_engine, client, cid, device, owner)
    mock_orchestrator.request = AsyncMock(side_effect=lambda method, *a, **kw: (
        ISOLATED_CONFIG if method == "config.get" else {"messages": [], "groups": [], "sessions": []}))
    return w


# Limitar el aparato o a la persona hace lo mismo; un aparato del hogar no tiene persona.
LIMITS = {
    "aparato del hogar": ("salon", lambda e, w: _limit_device(e, "salon", ["a"])),
    "aparato de Ana": ("ana", lambda e, w: _limit_device(e, "ana", ["a"])),
    "Ana": ("ana", lambda e, w: _limit_person(e, w.ids["ana"], ["a"])),
}


@pytest.fixture(params=LIMITS)
def limited(request, db_engine, world):
    who, limit = LIMITS[request.param]
    limit(db_engine, world)
    return who, world[who]


CALLS = {
    "abrir": lambda c, cid, h: c.get(f"/conversations/{cid}", headers=h),
    "historial": lambda c, cid, h: c.get(f"/conversations/{cid}/messages", headers=h),
    "aprobaciones": lambda c, cid, h: c.get(f"/conversations/{cid}/approvals", headers=h),
    "grupo": lambda c, cid, h: c.put(f"/conversations/{cid}/group", json={"group": None}, headers=h),
    "escribir": lambda c, cid, h: c.post(f"/conversations/{cid}/messages", json={"text": "x"}, headers=h),
    "adjunto": lambda c, cid, h: c.get(f"/conversations/{cid}/messages/m1/attachments/0", headers=h),
    "retirar": lambda c, cid, h: c.delete(f"/conversations/{cid}/messages/m1", headers=h),
    "parar": lambda c, cid, h: c.post(f"/conversations/{cid}/cancel", headers=h),
    "voz": lambda c, cid, h: c.post(f"/conversations/{cid}/messages/m1/speech", headers=h),
    "v1": lambda c, cid, h: c.post("/v1/chat/completions", headers={**h, "x-fogar-conversation": cid},
                                   json={"messages": [{"role": "user", "content": "x"}]}),
}


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("cid", ["comun", "de-sito"])
def test_a_conversation_of_another_agent_does_not_exist(client, limited, call, cid):
    _, headers = limited
    r = CALLS[call](client, cid, headers)
    missing = CALLS[call](client, "no-existe", headers)
    assert r.status_code == missing.status_code == 404 and r.json() == missing.json()


def test_the_list_leaves_them_out_and_keeps_ones_own(client, limited):
    who, headers = limited
    listed = [c["id"] for c in client.get("/conversations", headers=headers).json()]
    assert listed == (["de-ana"] if who == "ana" else [])


def _close_code(client, token: str, **handshake) -> int:
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"token": token, "protocol": 5, "input_mode": "text", "output_mode": ["text"],
                      **handshake})
        ws.receive_text()
    return exc.value.code


def test_the_websocket_refuses_them(client, limited):
    who, _ = limited
    assert _close_code(client, f"key-{who}", conversation="comun") == 4100
    assert _close_code(client, f"key-{who}", conversation="no-existe") == 4100
    assert _close_code(client, f"key-{who}", agent="main") == 4020


def test_ones_own_can_be_read_but_not_continued(client, db_engine, world):
    _limit_person(db_engine, world.ids["ana"], ["a"])
    for call in ("abrir", "historial", "aprobaciones"):
        assert CALLS[call](client, "de-ana", world.ana).status_code == 200
    r = CALLS["escribir"](client, "de-ana", world.ana)
    assert (r.status_code, r.json()["detail"]) == (403, "agent_not_permitted")
    assert CALLS["v1"](client, "de-ana", world.ana).status_code == 403
    assert _close_code(client, "key-ana", conversation="de-ana") == 4020


def test_the_approvals_of_an_agent_one_lost_are_not_shown_nor_answered(client, db_engine, world):
    world["approvals"] = Approvals(
        client.app.state.conversations.index, client.app.state.channel_hub, OpenClaw().request)
    client.app.state.approvals, world["portal"] = world["approvals"], client.portal
    approval = _ask(world, world["de-ana"])
    assert [a["id"] for a in CALLS["aprobaciones"](client, "de-ana", world.ana).json()] == [approval]
    _limit_person(db_engine, world.ids["ana"], ["a"])
    assert CALLS["aprobaciones"](client, "de-ana", world.ana).json() == []
    assert client.get("/approvals", headers=world.ana).json() == []
    r = client.post(f"/approvals/{approval}", json={"decision": "approve"}, headers=world.ana)
    assert r.status_code == 404


def test_events_do_not_follow_them(client, db_engine, world):
    """Ni turnos ni avisos: `/events` no se adjunta al canal de una conversación que no existe
    para esa persona, y sí al de una de un agente suyo."""
    _limit_person(db_engine, world.ids["ana"], ["a"])
    _device_rec, config = asyncio.run(db_client.get_session("key-ana"))
    ok = _conversation(db_engine, client, "de-a", "salon", None)
    ok = type(ok)(**{**ok.__dict__, "agent": "a", "session_key": "agent:a:fogar-de-a"})

    async def attached() -> tuple[bool, bool]:
        state = client.app.state
        device = state.events.open(_device_rec, config)
        try:
            return tuple(device.attach(state.channel_hub.get_or_create(c)) is not None
                         for c in (world.comun, ok))
        finally:
            state.events.close_device("ana")

    assert client.portal.call(attached) == (False, True)


# --- la persona ∩ el aparato ---


@pytest.mark.parametrize("person, device, effective", [
    (None, None, None), (["a", "main"], None, {"a", "main"}), (None, ["a"], {"a"}),
    (["a", "main"], ["A"], {"a"}), (["a"], ["a", "main"], {"a"}), (["a"], ["main"], set()),
    ([], None, set()), ([], ["a"], set()),
])
def test_a_device_may_have_fewer_agents_never_more(db_engine, world, person, device, effective):
    _limit_person(db_engine, world.ids["ana"], person)
    _limit_device(db_engine, "ana", device)
    client, config = asyncio.run(db_client.get_session("key-ana"))
    assert client.agents == effective
    assert (None if config.allowed_agents is None else set(config.allowed_agents)) == effective


def test_a_new_device_of_a_limited_person_is_born_limited(client, admin_headers, world):
    r = client.post("/home/users", headers=admin_headers, json={
        "username": "joan", "display_name": "Joan", "password": PW, "agent": "a", "allowed_agents": ["a"]})
    assert r.status_code == 201, r.text
    chose_her_own(r.json()["id"])
    # La contraseña solo viaja por loopback (o HTTPS).
    local = TestClient(client.app, client=("127.0.0.1", 50000))
    login = local.post("/auth/login", json={"username": "joan", "password": PW, "device_name": "móvil"})
    token = login.json()["token"]
    joan = {"authorization": f"Bearer {token}"}
    assert client.get("/conversations/agents", headers=joan).json() == {"agents": ["a"], "default": "a"}
    assert client.get("/conversations", headers=joan).json() == []
    r = client.post("/conversations", json={"agent": "main"}, headers=joan)
    assert (r.status_code, r.json()["detail"]) == (422, "agent_not_permitted")
    assert client.post("/conversations", json={}, headers=joan).json()["agent"] == "a"
    models = {m["id"] for m in client.get("/v1/models", headers=joan).json()["data"]}
    assert models == {"fogar-gateway", "a"}
    r = client.post("/v1/chat/completions", headers=joan,
                    json={"model": "main", "messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 403
    assert _close_code(client, token, agent="main") == 4020
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"token": token, "protocol": 5, "input_mode": "text", "output_mode": ["text"]})
        assert ws.receive_json()["agent"] == "a"


@pytest.mark.parametrize("broken", ["{", '"a"', "7", "", "null"])
def test_an_unreadable_list_grants_nothing_and_can_be_repaired(
    client, db_engine, admin_headers, world, broken
):
    _limit_person(db_engine, world.ids["ana"], broken)
    assert client.get("/conversations", headers=world.ana).status_code == 500
    assert _close_code(client, "key-ana") == 1011
    rows = {u["username"]: u for u in client.get("/home/users", headers=admin_headers).json()}
    assert rows["ana"]["allowed_agents"] == []
    r = client.patch(f"/home/users/{world.ids['ana']}", json={"allowed_agents": None}, headers=admin_headers)
    assert r.status_code == 200 and client.get("/conversations", headers=world.ana).status_code == 200


def test_an_owner_has_them_all_whatever_is_written(client, db_engine, admin_headers, world):
    _limit_person(db_engine, world.ids["sito"], "{")
    assert client.get("/conversations/comun", headers=world.sito).status_code == 200
    r = client.patch(f"/home/users/{world.ids['sito']}", json={"allowed_agents": ["a"], "agent": "a"},
                     headers=admin_headers)
    assert (r.status_code, r.json()["detail"]) == (422, "owner_has_all_agents")


# --- quién la pone y cómo ---


def _new(client, headers, **extra):
    return client.post("/home/users", headers=headers, json={
        "username": "joan", "display_name": "Joan", "password": PW, **extra})


def test_creating_someone_needs_their_agents(client, admin_headers, world):
    assert _new(client, admin_headers).status_code == 422
    r = _new(client, admin_headers, allowed_agents=["a"])
    assert (r.status_code, r.json()["detail"]) == (422, "agent_required")
    r = _new(client, admin_headers, allowed_agents=["a"], agent="main")
    assert (r.status_code, r.json()["detail"]) == (422, "agent_not_allowed")
    r = _new(client, admin_headers, allowed_agents=["A"], agent="a")
    assert r.status_code == 201 and r.json()["allowed_agents"] == ["a"]
    uid = r.json()["id"]
    for body, detail in (({"agent": None}, "agent_required"), ({"agent": "main"}, "agent_not_allowed"),
                         ({"allowed_agents": ["main"]}, "agent_not_allowed")):
        r = client.patch(f"/home/users/{uid}", json=body, headers=admin_headers)
        assert (r.status_code, r.json()["detail"]) == (422, detail)
    r = client.patch(f"/home/users/{uid}", json={"display_name": "J"}, headers=admin_headers)
    assert r.json()["allowed_agents"] == ["a"]  # lo que no llega no cambia


def test_a_limited_admin_gives_only_what_they_have(client, db_engine, world):
    admi, ana = world.admi, world.ids["ana"]
    _limit_person(db_engine, world.ids["admi"], ["a"])
    _limit_person(db_engine, ana, [])
    for r in (_new(client, admi, allowed_agents=None), _new(client, admi, allowed_agents=["main"], agent="main"),
              client.patch(f"/home/users/{ana}", json={"allowed_agents": None}, headers=admi),
              client.patch(f"/home/users/{ana}", json={"allowed_agents": ["main", "openclaw"], "agent": "main"},
                           headers=admi)):
        assert (r.status_code, r.json()["detail"]) == (403, "agents_not_yours")
    r = client.patch(f"/home/users/{ana}", json={"allowed_agents": ["a"], "agent": "a"}, headers=admi)
    assert r.status_code == 200, r.text
    assert _new(client, admi, allowed_agents=["a"], agent="a").status_code == 201


def test_nobody_changes_their_own_list_nor_an_admin_an_owners(client, db_engine, world):
    me = world.ids["admi"]
    for agents in (["a"], []):
        r = client.patch(f"/home/users/{me}", json={"allowed_agents": agents, "agent": None}, headers=world.admi)
        assert (r.status_code, r.json()["detail"]) == (403, "own_agents")
    r = client.patch(f"/home/users/{world.ids['sito']}", json={"allowed_agents": ["a"]}, headers=world.admi)
    assert (r.status_code, r.json()["detail"]) == (403, "owner_only")
    r = client.patch(f"/home/users/{world.ids['ana']}", json={"allowed_agents": ["a"]}, headers=world.ana)
    assert r.status_code == 403


def test_the_change_is_audited_with_the_delta(client, db_engine, world):
    r = client.patch(f"/home/users/{world.ids['ana']}", json={"allowed_agents": ["main", "a"], "agent": "a"},
                     headers=world.sito)
    assert r.status_code == 200, r.text
    with Session(db_engine) as s:
        row = s.exec(select(AuditEventRecord).where(AuditEventRecord.action == "home.users.update")).one()
    assert json.loads(row.detail) == {"was_agents": "*", "agents": "a,main"}
    assert row.user_id == world.ids["sito"] and row.resource_id == world.ids["ana"]


def test_the_change_cuts_the_persons_events_now(client, db_engine, world, monkeypatch):
    cut = []
    monkeypatch.setattr("fogar_gateway.api.home_routes.close_client_events", lambda app, cid: cut.append(cid))
    url = f"/home/users/{world.ids['ana']}"
    assert client.patch(url, json={"allowed_agents": ["a"], "agent": "a"}, headers=world.sito).status_code == 200
    assert cut == ["ana"]
    assert client.patch(url, json={"allowed_agents": ["a"]}, headers=world.sito).status_code == 200
    assert cut == ["ana"]  # la misma lista no corta nada


# --- carreras y huecos de la revisión ---


async def _events_open(client_app, who: str):
    device, config = await db_client.get_session(f"key-{who}")
    return client_app.state.events.open(device, config)


def test_events_reopened_with_another_list_drop_the_old_channels(client, db_engine, world):
    """Aunque el corte se pierda, al reconectar no queda adjunto a lo que ya no puede ver, y
    escribir se decide con la lista de ahora, no con la del `/events` abierto."""
    channel = client.app.state.channel_hub.get_or_create(world.comun)
    old = client.portal.call(_events_open, client.app, "ana")
    assert old.adapter_for(channel) is not None
    _limit_person(db_engine, world.ids["ana"], ["a"])
    r = CALLS["escribir"](client, "de-ana", world.ana)
    assert (r.status_code, r.json()["detail"]) == (403, "agent_not_permitted")
    new = client.portal.call(_events_open, client.app, "ana")
    assert old.closed and new is not old and new.adapter_for(channel) is None
    client.portal.call(client.app.state.events.close_device, "ana")


def test_a_change_while_events_opens_is_not_missed(client, db_engine, world, monkeypatch):
    """La lista cambia entre leerla y abrir: el corte aún no encuentra nada; el stream se cierra solo."""
    hub = client.app.state.events
    real = hub.open

    def late(*args, **kwargs):
        _limit_person(db_engine, world.ids["ana"], ["a"])
        return real(*args, **kwargs)

    monkeypatch.setattr(hub, "open", late)
    r = client.get("/events", headers=world.ana)
    assert r.status_code == 200 and r.text == "retry: 1000\n\n"
    assert hub.device("ana") is None


def test_two_changes_at_once_do_not_give_back_a_removed_agent(client, db_engine, world, monkeypatch):
    from fogar_gateway.api import home_routes

    ana = world.ids["ana"]
    _limit_person(db_engine, world.ids["admi"], ["a"])
    _limit_person(db_engine, ana, ["a"])
    real = home_routes.check

    def check(*args, **kwargs):
        _limit_person(db_engine, ana, ["b"])  # el dueño los cambia justo ahora
        return real(*args, **kwargs)

    monkeypatch.setattr(home_routes, "check", check)
    r = client.patch(f"/home/users/{ana}", json={"allowed_agents": ["a"], "agent": "a"}, headers=world.admi)
    assert (r.status_code, r.json()["detail"]) == (409, "user_changed")
    with Session(db_engine) as s:
        assert json.loads(s.get(MembershipRecord, (ana, "home")).allowed_agents) == ["b"]


def test_an_owner_who_stops_being_one_needs_their_agents(client, db_engine, world):
    url = f"/home/users/{world.ids['ana']}"
    # Da igual lo que tuviera antes de ser dueña: se elige otra vez.
    for body in ({"allowed_agents": ["a"], "agent": "a"}, {"role": "owner"}):
        assert client.patch(url, json=body, headers=world.sito).status_code == 200
    r = client.patch(url, json={"role": "member"}, headers=world.sito)
    assert (r.status_code, r.json()["detail"]) == (422, "choose_agents")
    rows = {u["username"]: u for u in client.get("/home/users", headers=world.sito).json()}
    assert rows["ana"]["role"] == "owner"  # no se ha cambiado nada
    r = client.patch(url, json={"role": "member", "allowed_agents": ["main"], "agent": "main"}, headers=world.sito)
    assert r.status_code == 200 and r.json()["allowed_agents"] == ["main"]
    with Session(db_engine) as s:
        rows = s.exec(select(AuditEventRecord).where(AuditEventRecord.action == "home.users.update")).all()
    assert json.loads(rows[-1].detail) == {
        "was_role": "owner", "role": "member", "was_agents": "*", "agents": "main"
    }
    assert client.patch(url, json={"role": "owner"}, headers=world.sito).status_code == 200
    r = client.patch(url, json={"role": "admin", "allowed_agents": None}, headers=world.sito)  # todos, dicho
    assert r.status_code == 200 and r.json()["allowed_agents"] is None


def test_a_device_pinned_to_a_lost_agent_uses_the_persons(client, db_engine, world):
    with Session(db_engine) as s:
        rec = s.get(ClientRecord, "ana")
        rec.default_agent = "main"
        s.add(rec)
        s.commit()
    r = client.patch(f"/home/users/{world.ids['ana']}", json={"allowed_agents": ["a"], "agent": "a"}, headers=world.sito)
    assert r.status_code == 200
    assert client.post("/conversations", json={}, headers=world.ana).json()["agent"] == "a"


def test_the_audit_masks_conversations_of_agents_one_cannot_use(client, db_engine, world):
    from fogar_gateway.services.audit import foreign_conversations
    from fogar_gateway.services.authz import Actor

    def foreign(user: str, agents) -> list[bool]:
        actor = Actor("user", "admin", "home", world.ids[user], user, frozenset(), "http", "t", agents=agents)
        with Session(db_engine) as s:
            check = foreign_conversations(s, actor, {"comun", "de-ana", "no-existe"})
        return [check(c) for c in ("comun", "de-ana", "no-existe", None)]

    assert foreign("admi", None) == [False, True, True, False]
    assert foreign("admi", frozenset({"a"})) == [True, True, True, False]
    assert foreign("ana", frozenset({"a"})) == [True, False, True, False]
