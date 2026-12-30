"""Un agente propio es de una sola persona: nadie más lo usa, tampoco con «todos» ni desde un aparato
del hogar, y quien espera al suyo no acaba en el del hogar."""

import asyncio
import json

import pytest
from sqlmodel import Session
from starlette.websockets import WebSocketDisconnect

from fogar_gateway.core.agent_policy import AgentPolicyError, resolve_agent
from fogar_gateway.core.config import settings
from fogar_gateway.db.models import (
    ClientRecord,
    HomeRecord,
    MembershipRecord,
    PersonalAgentRecord,
)
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.departures import _erase_person
from fogar_gateway.services.personal_agents import AgentTaken, reserve
from tests.integration.test_person_agents import (
    PW,
    _close_code,
    _events_open,
    _limit_device,
    _limit_person,
)
from tests.integration.test_person_agents import world as world

ROSTER = ("main", "a", "casa-ana")


@pytest.fixture
def owned(client, db_engine, world, mock_orchestrator):
    """`casa-ana` es de Ana; todos los demás tienen «todos». El común es `main`."""
    mock_orchestrator.gateway_info.agents = ROSTER
    _own(db_engine, "casa-ana", world.ids["ana"])
    return world


def _own(db_engine, agent: str, user_id: str | None, state: str = "ready") -> None:
    with Session(db_engine) as s:
        s.merge(PersonalAgentRecord(agent_id=agent, user_id=user_id, state=state))
        s.commit()


def _change(db_engine, model, key, **values) -> None:
    with Session(db_engine) as s:
        rec = s.get(model, key)
        for k, v in values.items():
            setattr(rec, k, v)
        s.add(rec)
        s.commit()


def _v1(client, headers, **extra):
    return client.post("/v1/chat/completions", headers=headers,
                       json={"messages": [{"role": "user", "content": "x"}], **extra})


def _refused(client, headers, token: str, agent: str | None, why="agent_not_permitted", code=4020) -> None:
    """Ninguna de las tres puertas deja hablar con él (`None` = el que toque por defecto)."""
    r = client.post("/conversations", json={"agent": agent} if agent else {}, headers=headers)
    assert (r.status_code, r.json()["detail"]) == (422, why)
    r = _v1(client, headers, **({"model": agent} if agent else {}))
    assert (r.status_code, r.json()["reason"]) == (403, why)
    assert _close_code(client, token, **({"agent": agent} if agent else {})) == code


# --- nadie más ---


@pytest.mark.parametrize("who", ["salon", "sito", "admi"])
@pytest.mark.parametrize("roster", [True, False])
def test_nobody_else_uses_it_even_with_all_agents(client, owned, mock_orchestrator, who, roster):
    if not roster:
        mock_orchestrator.gateway_info = None
    _refused(client, owned[who], f"key-{who}", "casa-ana")
    _refused(client, owned[who], f"key-{who}", "CASA-Ana")


@pytest.mark.parametrize("who", ["salon", "sito"])
def test_nobody_else_sees_it_in_the_lists(client, owned, who):
    agents = client.get("/conversations/agents", headers=owned[who]).json()
    assert agents == {"agents": ["main", "a"], "default": "main"}
    models = {m["id"] for m in client.get("/v1/models", headers=owned[who]).json()["data"]}
    assert models == {"fogar-gateway", "main", "a"}


def test_its_person_uses_it_and_keeps_the_rest(client, owned):
    assert client.get("/conversations/agents", headers=owned.ana).json()["agents"] == list(ROSTER)
    r = client.post("/conversations", json={"agent": "casa-ana"}, headers=owned.ana)
    assert r.status_code == 201 and r.json()["agent"] == "casa-ana"
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"token": "key-ana", "protocol": 5, "input_mode": "text", "output_mode": ["text"],
                      "agent": "casa-ana"})
        assert ws.receive_json()["agent"] == "casa-ana"


def test_naming_it_in_a_list_or_a_default_does_not_give_it(client, db_engine, owned):
    """Una fila escrita a mano, o de antes: la regla no depende de las listas."""
    _limit_device(db_engine, "salon", ["casa-ana", "a"])
    _refused(client, owned.salon, "key-salon", "casa-ana")
    device, config = asyncio.run(db_client.get_session("key-salon"))
    assert device.agents == {"a"} and config.allowed_agents == ["a"]
    _change(db_engine, ClientRecord, "admi", default_agent="casa-ana")
    assert client.post("/conversations", json={}, headers=owned.admi).json()["agent"] == "main"


def test_a_default_of_the_house_that_is_someones_is_refused(client, db_engine, owned, monkeypatch):
    _change(db_engine, HomeRecord, "home", agent="casa-ana")
    _refused(client, owned.salon, "key-salon", None)
    _change(db_engine, HomeRecord, "home", agent=None)
    monkeypatch.setattr(settings, "DEFAULT_AGENT", "casa-ana")
    _refused(client, owned.salon, "key-salon", None)


def test_an_open_session_and_events_lose_it(client, db_engine, owned, monkeypatch):
    monkeypatch.setattr(settings, "SESSION_REVALIDATE_INTERVAL_S", 0.05)
    old = client.portal.call(_events_open, client.app, "sito")
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"token": "key-sito", "protocol": 5, "input_mode": "text", "output_mode": ["text"],
                      "agent": "a"})
        assert ws.receive_json()["agent"] == "a"
        _own(db_engine, "a", owned.ids["ana"])
        while True:
            ws.receive_text()
    assert exc.value.code == 4020
    new = client.portal.call(_events_open, client.app, "sito")
    assert old.closed and new is not old
    client.portal.call(client.app.state.events.close_device, "sito")


@pytest.mark.parametrize("gone", [False, True])
def test_deleting_its_person_leaves_it_to_nobody(client, db_engine, owned, gone):
    _change(db_engine, PersonalAgentRecord, "casa-ana", workspace="/w")
    assert client.delete(f"/home/users/{owned.ids['ana']}", headers=owned.sito).status_code == 204
    if gone:  # las de antes de que hubiera baja
        _erase_person(owned.ids["ana"])
    with Session(db_engine) as s:
        assert (s.get(PersonalAgentRecord, "casa-ana").user_id is None) == gone
    for who in ("salon", "sito"):
        _refused(client, owned[who], f"key-{who}", "casa-ana")


# --- un alta a medias ---


@pytest.mark.parametrize("who", ["ana", "sito"])
def test_someone_waiting_for_theirs_never_falls_to_the_house(client, db_engine, world, mock_orchestrator, who):
    """También un dueño, y aunque el aparato, la persona o la casa digan otro."""
    mock_orchestrator.gateway_info.agents = (*ROSTER, "casa-sito")
    _own(db_engine, f"casa-{who}", world.ids[who], "pending")
    _change(db_engine, HomeRecord, "home", agent="main")
    for agent in (None, "main"):
        _refused(client, world[who], f"key-{who}", agent)
    _refused(client, world[who], f"key-{who}", f"casa-{who}", "agent_not_ready", 4902)
    _change(db_engine, ClientRecord, who, default_agent="main")
    _refused(client, world[who], f"key-{who}", None)
    assert client.get("/conversations/agents", headers=world[who]).json() == {"agents": [], "default": None}
    _own(db_engine, f"casa-{who}", world.ids[who], "ready")
    assert client.post("/conversations", json={"agent": f"casa-{who}"}, headers=world[who]).status_code == 201


def test_an_owner_waiting_for_theirs_still_manages_the_house(client, db_engine, world):
    """Esperar al suyo quita hablar, no administrar: si no, un alta fallida no la arregla nadie."""
    _own(db_engine, "casa-sito", world.ids["sito"], "pending")
    r = client.patch(f"/home/users/{world.ids['ana']}", headers=world.sito, json={"display_name": "Ana B"})
    assert r.status_code == 200, r.text
    assert client.post("/home/devices/salon/rotate-key", headers=world.sito).status_code == 200
    # Ve la conversación común, pero no habla en ella.
    r = client.post("/conversations/comun/messages", headers=world.sito, json={"text": "x"})
    assert (r.status_code, r.json()["detail"]) == (403, "agent_not_permitted")
    assert _close_code(client, "key-sito", conversation="comun") == 4020
    r = client.post("/v1/chat/completions", headers={**world.sito, "x-fogar-conversation": "comun"},
                    json={"messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 403


def test_without_agents_of_their_own_all_stays_the_same(client, db_engine, world):
    _change(db_engine, HomeRecord, "home", agent="main")
    for who in ("salon", "ana", "sito"):
        assert client.post("/conversations", json={}, headers=world[who]).json()["agent"] == "main"
    _, config = asyncio.run(db_client.get_session("key-ana"))
    assert config.allowed_agents is None and resolve_agent("cualquiera", config, None) == "cualquiera"


# --- repartirlo ---


def test_nobody_can_be_given_someone_elses(client, db_engine, owned):
    h, admi = owned.sito, f"/home/users/{owned.ids['admi']}"
    new = {"username": "joan", "display_name": "Joan", "password": PW}
    for r in (
        client.post("/home/users", headers=h, json={**new, "allowed_agents": None, "agent": "casa-ana"}),
        client.post("/home/users", headers=h, json={**new, "allowed_agents": ["a", "casa-ana"], "agent": "a"}),
        client.patch(admi, headers=h, json={"agent": "casa-ana"}),
        client.patch(admi, headers=h, json={"allowed_agents": ["a", "casa-ana"], "agent": "a"}),
        client.patch("/home", headers=h, json={"agent": "Casa-Ana"}),
        client.post("/home/devices", headers=h, json={"name": "Tele", "default_agent": "casa-ana"}),
        client.post("/home/devices", headers=h, json={"name": "Tele", "allowed_agents": ["casa-ana"]}),
        client.patch("/home/devices/salon", headers=h, json={"default_agent": "casa-ana"}),
        client.patch("/home/devices/admi", headers=h, json={"allowed_agents": ["casa-ana"]}),
        client.post("/home/pairing", headers=h, json={"default_agent": "casa-ana"}),
    ):
        assert (r.status_code, r.json()["detail"]) == (422, "agent_is_personal"), r.request.url
    # A su persona y a su aparato, sí.
    ana = f"/home/users/{owned.ids['ana']}"
    r = client.patch(ana, headers=h, json={"agent": "casa-ana", "allowed_agents": ["casa-ana"]})
    assert r.status_code == 200, r.text
    assert client.patch("/home/devices/ana", headers=h, json={"default_agent": "casa-ana"}).status_code == 200


def test_the_device_someone_limited_creates_does_not_inherit_theirs(client, db_engine, owned):
    _change(db_engine, MembershipRecord, (owned.ids["admi"], "home"), agent="casa-admi",
            allowed_agents=json.dumps(["casa-admi", "a"]))
    _own(db_engine, "casa-admi", owned.ids["admi"])
    r = client.post("/home/devices", headers=owned.admi, json={"name": "Tele"})
    assert r.status_code == 201, r.text
    assert (r.json()["allowed_agents"], r.json()["default_agent"]) == (["a"], "a")


def test_who_has_all_agents_still_manages_its_person(client, owned):
    """No ver su agente no es «puede más que tú»: el dueño y el administrador la siguen llevando."""
    for headers in (owned.sito, owned.admi):
        r = client.patch(f"/home/users/{owned.ids['ana']}", headers=headers, json={"display_name": "Ana B"})
        assert r.status_code == 200, r.text
        r = client.patch("/home/devices/ana", headers=headers, json={"name": "Móvil de Ana"})
        assert r.status_code == 200, r.text


# --- reservarlo ---


def test_reserving_never_takes_one_in_use(db_engine, world, monkeypatch):
    ana = world.ids["ana"]
    _limit_person(db_engine, ana, ["de-lista"])
    _limit_device(db_engine, "salon", ["De-Aparato"])
    _change(db_engine, HomeRecord, "home", agent="de-casa")
    _change(db_engine, MembershipRecord, (ana, "home"), agent="de-persona")
    _change(db_engine, ClientRecord, "sito", default_agent="fijado")
    _own(db_engine, "huerfano", None)
    monkeypatch.setattr(settings, "DEFAULT_AGENT", "instalado")
    with Session(db_engine) as s:
        for taken in ("de-lista", "de-aparato", "de-casa", "de-persona", "fijado", "huerfano", "instalado", "main"):
            with pytest.raises(AgentTaken):
                reserve(s, taken, ana)
        for bad in ("con espacio", "Mayus", "a:b", ""):
            with pytest.raises(ValueError):
                reserve(s, bad, ana)
        assert reserve(s, "lista", ana).state == "pending"  # parte de otro nombre no cuenta
        with pytest.raises(AgentTaken):
            reserve(s, "lista", world.ids["sito"])


def test_a_denied_agent_is_refused_without_a_roster(owned):
    _, config = asyncio.run(db_client.get_session("key-sito"))
    with pytest.raises(AgentPolicyError) as e:
        resolve_agent("casa-ana", config, None)
    assert e.value.kind == "not_permitted"
