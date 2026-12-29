"""Gestión de agentes: comunes creados por Fogar, uno propio para quien ya existe, y cambiar nombre,
modelo o lo que puede usar. Siempre cerrados: lo que no se puede comprobar no habla."""

import json
from unittest.mock import AsyncMock

import pytest
from sqlmodel import Session, select
from starlette.websockets import WebSocketDisconnect

from fogar_gateway.core.config import settings
from fogar_gateway.db.models import (
    ClientRecord,
    ConversationRecord,
    HomeRecord,
    MembershipRecord,
    PersonalAgentRecord,
)
from fogar_gateway.services import conversations
from fogar_gateway.services.openclaw import closed_agents
from tests.integration.test_agent_setup import (
    CHAT,
    MACHINE,
    OPENED,
    _new,
    _state,
)
from tests.integration.test_agent_setup import oc as oc
from tests.integration.test_agent_setup import ready as ready
from tests.integration.test_person_agents import (
    PW,
    _close_code,
    _device,
    _limit_device,
    _limit_person,
)
from tests.integration.test_person_agents import world as world


def _common(client, headers=MACHINE, id="cocina", name="Cocina", **extra):
    return client.post("/home/agents", headers=headers, json={"id": id, "name": name, **extra})


def _agents(client, headers=MACHINE) -> dict[str, dict]:
    r = client.get("/home/agents", headers=headers)
    assert r.status_code == 200, r.text
    return {a["id"]: a for a in r.json()["agents"]}


def _patch(client, id, headers=MACHINE, **change):
    return client.patch(f"/home/agents/{id}", headers=headers, json=change)


def _talks(client, headers, agent=None) -> int:
    return client.post("/conversations", headers=headers, json={"agent": agent} if agent else {}).status_code


def _set(db_engine, model, key, **values) -> None:
    with Session(db_engine) as s:
        row = s.get(model, key)
        for k, v in values.items():
            setattr(row, k, v)
        s.add(row)
        s.commit()


@pytest.fixture
def common(client, oc):
    assert _common(client).status_code == 201
    oc.step()
    return oc


# --- uno común ---


def test_a_common_one_is_closed_and_for_whoever_has_all_or_has_it_listed(client, db_engine, oc, world):
    assert _common(client, tools=["home", "web"]).json() == {"id": "cocina", "state": "pending", "reason": None}
    assert _talks(client, world.sito, "cocina") == 422  # sin comprobar, nadie: tampoco un dueño
    oc.offered = ["web_search", "ha_search"]
    assert oc.step() is False
    entry = oc.entries["cocina"]
    assert entry["name"] == "Cocina" and entry["tools"]["allow"] == ["web_search", "web_fetch", "ha_*"]
    assert closed_agents.is_closed(entry, ("web", "home"))
    assert _talks(client, world.sito, "cocina") == _talks(client, world.salon, "cocina") == 201
    _limit_person(db_engine, world.ids["ana"], ["main"])
    assert _talks(client, world.ana, "cocina") == 422
    _limit_person(db_engine, world.ids["ana"], ["main", "cocina"])
    assert _talks(client, world.ana, "cocina") == 201


def test_a_common_one_opened_by_hand_talks_to_nobody_until_closed_again(client, common, world):
    common.touch(cocina={**common.entries["cocina"], **OPENED})
    common.step()
    a = _agents(client)["cocina"]
    assert (a["state"], a["reason"], a["people"]) == ("pending", "agent_changed", [])
    assert _talks(client, world.sito, "cocina") == _talks(client, world.salon, "cocina") == 422
    assert client.post("/home/agents/cocina/retry", headers=MACHINE).status_code == 202
    common.step()
    assert _agents(client)["cocina"]["state"] == "ready" and _talks(client, world.salon, "cocina") == 201


def test_a_new_person_never_takes_the_name_of_a_common_one(client, db_engine, common):
    del common.entries["cocina"]  # aunque OpenClaw ya no lo tenga
    common.version += 1
    assert _new(client, username="cocina").json()["detail"] == "agent_name_taken"
    with Session(db_engine) as s:
        assert s.get(PersonalAgentRecord, "cocina").shared is True


def test_creating_one_needs_openclaw_a_free_name_and_a_known_model(client, oc):
    assert _common(client, id="main").json()["detail"] == "agent_name_taken"
    assert _common(client, model="otro/tres").json()["detail"] == "model_not_found"
    for tools in ([], ["exec"], None):
        assert _common(client, tools=tools).status_code == (201 if tools is None else 422)
    oc.up = False
    r = _common(client, id="otro")
    assert (r.status_code, r.json()["detail"]) == (503, "orchestrator_unavailable")


def test_someone_with_few_agents_neither_makes_a_common_one_nor_changes_what_they_cannot_use(
    client, db_engine, common, world
):
    _limit_person(db_engine, world.ids["admi"], ["main"])
    assert _common(client, world.admi, id="otro").status_code == 403
    assert _patch(client, "cocina", world.admi, name="X").status_code == 403
    assert client.post("/home/agents/cocina/retry", headers=world.admi).status_code == 403
    _limit_person(db_engine, world.ids["admi"], ["main", "cocina"])
    assert _patch(client, "cocina", world.admi, name="X").status_code == 200
    assert _common(client, world.ana, id="otro").status_code == 403


# --- quien tiene uno propio ---


def test_who_has_their_own_may_also_have_common_ones_and_no_other(client, common, db_engine):
    joan = _new(client).json()["id"]
    common.step()
    phone = _device(db_engine, "joan-movil", CHAT, joan)
    assert _talks(client, phone, "cocina") == 422
    url = f"/home/users/{joan}"
    r = client.patch(url, headers=MACHINE, json={"allowed_agents": ["joan", "cocina"]})
    assert r.status_code == 200 and r.json()["agent"] == "joan"
    assert _talks(client, phone, "cocina") == _talks(client, phone) == 201
    for change in ({"allowed_agents": ["joan", "cocina", "main"]}, {"allowed_agents": ["cocina"], "agent": "cocina"},
                   {"allowed_agents": None}, {"agent": "cocina"}):
        assert client.patch(url, headers=MACHINE, json=change).status_code == 422, change


def test_a_common_one_that_turned_out_to_be_someone_elses_is_not_for_who_has_their_own(client, oc, db_engine):
    """El nombre resultó ser de uno con terminal: quien ya lo usaba sigue, quien va «sin terminal» no."""
    joan = _new(client).json()["id"]
    oc.step()
    _common(client)
    client.patch(f"/home/users/{joan}", headers=MACHINE, json={"allowed_agents": ["joan", "cocina"]})
    oc.touch(cocina={"model": "x"})
    oc.step()
    assert _agents(client)["cocina"]["kind"] == "unmanaged"
    oc.gateway_info.agents = ["main", "joan", "cocina"]
    assert _talks(client, _device(db_engine, "joan-movil", CHAT, joan), "cocina") == 422


def test_someone_who_was_already_here_gets_their_own_and_leaves_the_rest(client, common, db_engine, world):
    ana = world.ids["ana"]
    _limit_person(db_engine, ana, ["main", "cocina"])
    _set(db_engine, ClientRecord, "ana", allowed_agents=json.dumps(["main"]), default_agent="main")
    r = client.post(f"/home/users/{ana}/agent", headers=MACHINE, json={"tools": ["reminders"], "name": "Duna"})
    assert r.status_code == 201, r.text
    assert (r.json()["agent"], r.json()["allowed_agents"]) == ("ana", ["ana", "cocina"])
    assert _talks(client, world.ana) == 422  # el suyo aún no está
    common.offered = ["reminder_create"]
    common.step()
    assert common.entries["ana"]["tools"]["allow"] == ["reminder_*"] and common.entries["ana"]["name"] == "Duna"
    r = client.post("/conversations", headers=world.ana, json={})
    assert (r.status_code, r.json()["agent"]) == (201, "ana")
    assert _talks(client, world.ana, "main") == 422
    again = client.post(f"/home/users/{ana}/agent", headers=MACHINE, json={"id": "ana2"})
    assert (again.status_code, again.json()["detail"]) == (409, "own_agent_exists")


def test_someone_with_all_agents_keeps_the_common_ones_with_their_own(client, common, world):
    r = client.post(f"/home/users/{world.ids['ana']}/agent", headers=MACHINE, json={})
    assert (r.status_code, r.json()["allowed_agents"]) == (201, ["ana", "cocina"])
    common.step()
    assert _talks(client, world.ana, "cocina") == 201 and _talks(client, world.ana, "main") == 422


def test_nobody_widens_their_own(client, ready, db_engine, world):
    _set(db_engine, PersonalAgentRecord, "joan", user_id=world.ids["admi"])
    r = _patch(client, "joan", world.admi, tools=["web", "tv"])
    assert (r.status_code, r.json()["detail"]) == (403, "own_agents")
    assert _patch(client, "joan", world.admi, name="Otro").status_code == 200


def test_nobody_widens_a_common_one_they_use_without_having_all(client, oc, db_engine, world):
    """Ampliar un común se lo da también a quien lo pide: pide «todos», como crearlo. Recortarlo, o
    cambiar nombre y modelo, basta con poder usarlo."""
    oc.offered = ["reminder_create"]
    assert _common(client, tools=["reminders"]).status_code == 201
    oc.step()
    _limit_person(db_engine, world.ids["admi"], ["cocina"])
    r = _patch(client, "cocina", world.admi, tools=["web", "tv", "home", "reminders"])
    assert (r.status_code, r.json()["detail"]) == (403, "agents_not_yours")
    with Session(db_engine) as s:
        assert s.get(PersonalAgentRecord, "cocina").tools == "reminders"
    assert _patch(client, "cocina", world.admi, name="X").status_code == 200
    _limit_person(db_engine, world.ids["admi"], None)
    assert _patch(client, "cocina", world.admi, tools=["web", "reminders"]).status_code == 200


@pytest.mark.parametrize("change", [{"tools": ["web"]}, {"name": "Otro"}])
def test_who_gains_power_meanwhile_keeps_their_agent(client, ready, db_engine, world, monkeypatch, change):
    """`admi` (solo `a`) decide que puede con Joan (solo el suyo); entre decidir y escribir, Joan pasa a
    poder más (`main`): 409 `user_changed`, sin tocar OpenClaw ni la fila."""
    from fogar_gateway.api import agent_routes

    _limit_person(db_engine, world.ids["admi"], ["a"])
    real = agent_routes.check

    def check(*args, **kwargs):
        decision = real(*args, **kwargs)
        _limit_person(db_engine, ready.user, ["joan", "main"])
        return decision

    monkeypatch.setattr(agent_routes, "check", check)
    before = dict(ready.entries["joan"])
    r = _patch(client, "joan", world.admi, **change)
    assert (r.status_code, r.json()["detail"]) == (409, "user_changed"), r.text
    assert ready.entries["joan"] == before
    with Session(db_engine) as s:
        assert s.get(PersonalAgentRecord, "joan").tools == "web,tv,home,reminders"


def test_adding_someone_with_their_own_agent_needs_the_agents_permission(client, oc, world):
    """Dar de alta a alguien con `own_agent` crea un agente en OpenClaw: pide «Crear y cambiar agentes»,
    como dárselo a quien ya existe. Con «Personas» solo, 403 y nada en OpenClaw."""
    r = client.post("/home/roles", headers=world.sito, json={
        "name": "Propio", "permissions": ["house.view", "house.control", "chat", "people"]})
    assert r.status_code == 201, r.text
    assert client.patch(f"/home/users/{world.ids['admi']}", headers=world.sito,
                        json={"role_id": r.json()["id"]}).status_code == 200
    assert client.post(f"/home/users/{world.ids['ana']}/agent", headers=world.admi, json={}).status_code == 403
    r = client.post("/home/users", headers=world.admi, json={
        "username": "pepa", "display_name": "Pepa", "password": PW, "own_agent": {"tools": ["web"]}})
    oc.step()
    assert r.status_code == 403 and "pepa" not in oc.entries, r.text


def test_who_cannot_be_given_one(client, oc, db_engine, world):
    def give(who, headers=MACHINE):
        return client.post(f"/home/users/{world.ids[who]}/agent", headers=headers, json={})
    assert give("sito").json()["detail"] == "owner_has_all_agents"
    assert give("admi", world.admi).json()["detail"] == "own_agents"
    assert give("ana", world.ana).status_code == 403
    oc.up = False
    # Quien no puede lo sabe antes de preguntar a OpenClaw: con OpenClaw caído, 403 y no 503.
    assert give("admi", world.admi).json()["detail"] == "own_agents"
    assert give("ana", world.ana).status_code == 403
    # También con un nombre elegido: ni 503 ni si ese nombre está cogido en OpenClaw.
    assert client.post(f"/home/users/{world.ids['admi']}/agent", headers=world.admi,
                       json={"id": "otro"}).json()["detail"] == "own_agents"
    assert client.post(f"/home/users/{world.ids['ana']}/agent", headers=world.ana,
                       json={"id": "otro"}).status_code == 403
    assert give("ana").status_code == 503
    with Session(db_engine) as s:
        assert s.get(MembershipRecord, (world.ids["ana"], "home")).allowed_agents is None


# --- cambiarlo ---


def test_name_and_model_change_without_stopping_anyone(client, common, world):
    before = common.entries["cocina"]
    r = _patch(client, "cocina", name="Fogones", model="claude/dos")
    assert (r.status_code, r.json()["state"]) == (200, "ready")
    assert common.entries["cocina"] == {**before, "name": "Fogones", "model": "claude/dos"}
    a = _agents(client)["cocina"]
    assert (a["name"], a["model"]) == ("Fogones", "claude/dos")
    assert _talks(client, world.salon, "cocina") == 201
    assert _patch(client, "cocina", model="otro/tres").json()["detail"] == "model_not_found"


def test_what_it_can_use_changes_only_once_checked(client, common, world):
    r = _patch(client, "cocina", tools=["web"])
    assert (r.status_code, r.json()["state"]) == (200, "pending")
    assert _talks(client, world.salon, "cocina") == 422
    common.offered = ["web_search", "tv_play"]  # OpenClaw aún le ofrece la tele
    common.step()
    assert _agents(client)["cocina"]["reason"] == "not_closed"
    common.offered = ["web_search"]
    client.post("/home/agents/cocina/retry", headers=MACHINE)
    common.step()
    assert _agents(client)["cocina"]["state"] == "ready"
    assert common.entries["cocina"]["tools"]["allow"] == ["web_search", "web_fetch"]


@pytest.mark.parametrize("listed", [None, ["cocina"]])
def test_whoever_was_talking_is_told_to_come_back(client, common, db_engine, world, monkeypatch, listed):
    """Los aparatos de la casa no se quedan fuera por un cambio de segundos: 49xx, también al volver."""
    monkeypatch.setattr(settings, "SESSION_REVALIDATE_INTERVAL_S", 0.05)
    _limit_device(db_engine, "salon", listed)
    chat = client.post("/conversations", headers=world.salon, json={"agent": "cocina"}).json()["id"]
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"token": "key-salon", "protocol": 5, "input_mode": "text", "output_mode": ["text"],
                      "conversation": chat})
        assert ws.receive_json()["agent"] == "cocina"
        _patch(client, "cocina", tools=["web"])
        while True:
            ws.receive_text()
    assert (exc.value.code, exc.value.reason) == (4902, "agent not ready")
    assert _close_code(client, "key-salon", conversation=chat) == _close_code(client, "key-salon", agent="cocina") == 4902
    say = {"json": {"text": "hola"}, "headers": world.salon}
    assert client.post(f"/conversations/{chat}/messages", **say).status_code == 403  # se ve, pero no habla
    _limit_device(db_engine, "salon", ["main"])
    assert _close_code(client, "key-salon", agent="cocina") == 4020  # no es suyo: esperar no sirve
    _limit_device(db_engine, "salon", listed)
    common.offered = ["web_search"]
    common.step()
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"token": "key-salon", "protocol": 5, "input_mode": "text", "output_mode": ["text"],
                      "conversation": chat})
        assert ws.receive_json()["agent"] == "cocina"


def test_with_a_common_one_too_a_change_of_their_own_is_also_a_wait(client, common, db_engine):
    joan = _new(client).json()["id"]
    common.step()
    client.patch(f"/home/users/{joan}", headers=MACHINE, json={"allowed_agents": ["joan", "cocina"]})
    phone = _device(db_engine, "joan-movil", CHAT, joan)
    assert _patch(client, "joan", tools=["web"]).status_code == 200
    assert _talks(client, phone, "cocina") == 422
    assert _close_code(client, "key-joan-movil", agent="cocina") == 4902
    assert _close_code(client, "key-joan-movil", agent="main") == 4020


def test_a_change_asked_before_a_restart_is_not_taken_for_someone_elses(client, common):
    _patch(client, "cocina", tools=["web"])
    common.setup._close.clear()  # lo que un reinicio olvida
    common.offered = ["web_search"]
    common.step()
    assert _agents(client)["cocina"]["state"] == "ready"


def test_a_change_during_the_check_is_not_lost(client, common, db_engine):
    """La comprobación era de lo de antes: no lo da por listo con lo nuevo sin escribir."""
    _patch(client, "cocina", tools=["web", "tv"])
    common.before_patch = lambda: _set(db_engine, PersonalAgentRecord, "cocina", tools="web")
    common.step()
    assert _agents(client)["cocina"]["state"] == "pending"
    common.offered = ["web_search"]
    common.step()
    assert common.entries["cocina"]["tools"]["allow"] == ["web_search", "web_fetch"]


def test_with_openclaw_down_or_the_agent_open_nothing_changes(client, common):
    common.up = False
    assert _patch(client, "cocina", tools=["web"]).status_code == 503
    common.up = True
    assert _agents(client)["cocina"]["state"] == "ready"
    common.touch(cocina={**common.entries["cocina"], **OPENED})  # aún sin repaso
    r = _patch(client, "cocina", name="X")
    assert (r.status_code, r.json()["detail"]) == (409, "agent_not_ready")


def test_nobody_changes_the_agent_of_someone_who_can_do_more(client, ready, db_engine, world):
    assert _patch(client, "joan", world.admi, name="Otro").status_code == 200
    _set(db_engine, MembershipRecord, (ready.user, "home"), role="owner")
    assert _patch(client, "joan", world.admi, name="Mío").status_code == 403
    assert client.post("/home/agents/joan/retry", headers=world.admi).status_code == 403


# --- verlos ---


def test_the_list_shows_all_and_fogar_never_touches_what_it_does_not_manage(client, common, db_engine, world):
    _new(client)
    common.step()
    agents = _agents(client)
    assert {i: a["kind"] for i, a in agents.items()} == {"main": "unmanaged", "cocina": "common", "joan": "own"}
    main = agents["main"]
    assert (main["default"], main["model"], main["terminal"], main["tools"]) == (True, "claude/dos", "server", None)
    assert set(main["people"]) == set(world.ids.values()) and main["household"] is True
    assert (agents["joan"]["household"], len(agents["joan"]["people"])) == (False, 1)
    assert agents["joan"]["user_id"] == agents["joan"]["people"][0]
    assert agents["cocina"]["tools"] == ["web", "tv", "home", "reminders"]
    for r in (_patch(client, "main", name="X"), client.post("/home/agents/main/retry", headers=MACHINE)):
        assert (r.status_code, r.json()["detail"]) == (404, "agent_not_managed")
    assert client.get("/home/agents", headers=world.ana).status_code == 403


def test_the_agent_of_the_house_can_be_a_common_one(client, common, db_engine, world):
    assert client.patch("/home", headers=MACHINE, json={"agent": "cocina"}).status_code == 200
    with Session(db_engine) as s:
        assert s.get(HomeRecord, "home").agent == "cocina"
    r = client.post("/conversations", headers=world.salon, json={})
    assert (r.status_code, r.json()["agent"]) == (201, "cocina")


def test_the_ones_from_before_stay_as_they_were(client, ready, db_engine):
    _set(db_engine, PersonalAgentRecord, "joan", tools=None)
    ready.step()
    assert _state(client) == ("ready", None) and len(ready.patches) == 1


# --- la lista de conversaciones, con los títulos ya en caché ---


def _titled(client, db_engine, mock_orchestrator, *extra: tuple[str, str]) -> None:
    """Más conversaciones del hogar (id, agente) y OpenClaw con un título y un grupo para cada una."""
    with Session(db_engine) as s:
        for cid, agent in extra:
            s.add(ConversationRecord(id=cid, client_id="salon", owner_user_id=None, home_id="home", agent=agent,
                                     session_key=f"agent:{agent}:fogar:{cid}", kind="created"))
        s.commit()
        keys = [r.session_key for r in s.exec(select(ConversationRecord)).all()]

    async def request(method, params, timeout=10.0):
        assert method == "sessions.list"
        rows = [{"key": k, "derivedTitle": f"Título {k.rsplit(':', 1)[1]}", "category": "Grupo"} for k in keys]
        return {"sessions": rows, "hasMore": False}

    mock_orchestrator.request = AsyncMock(wraps=request)


def _listed(client, headers) -> dict[str, str | None]:
    r = client.get("/conversations", headers=headers)
    assert r.status_code == 200, r.text
    assert all(c["title"] == f"Título {c['id']}" for c in r.json())  # el suyo, nunca el de otra
    return {c["id"]: c["group"] for c in r.json()}


def test_titles_only_of_the_agents_one_may_use_also_from_an_aged_cache(
    client, common, db_engine, world, mock_orchestrator, monkeypatch
):
    _titled(client, db_engine, mock_orchestrator, ("de-cocina", "cocina"))
    ana = f"/home/users/{world.ids['ana']}"
    assert client.patch(ana, headers=MACHINE, json={"allowed_agents": ["main"], "agent": "main"}).status_code == 200
    assert set(_listed(client, world.sito)) == {"comun", "de-sito", "de-cocina"}  # la caché, llena
    assert set(_listed(client, world.ana)) == {"comun", "de-ana"}
    # Caducada: se sirve lo último leído y se relee detrás; lo que se ve se decide igual en cada lista.
    monkeypatch.setattr(conversations, "TITLES_TTL_S", 0.0)
    r = client.get("/conversations", headers=world.ana)
    assert "de-cocina" not in r.text
    assert client.patch(ana, headers=MACHINE, json={"allowed_agents": ["main", "cocina"], "agent": "main"}).status_code == 200
    assert _listed(client, world.ana) == {"comun": "Grupo", "de-ana": "Grupo", "de-cocina": "Grupo"}
    assert client.patch(ana, headers=MACHINE, json={"allowed_agents": ["main"], "agent": "main"}).status_code == 200
    assert set(_listed(client, world.ana)) == {"comun", "de-ana"}
    # El límite del aparato, igual.
    assert client.patch("/home/devices/salon", headers=MACHINE, json={"allowed_agents": ["cocina"]}).status_code == 200
    assert set(_listed(client, world.salon)) == {"de-cocina"}


def test_a_new_common_agent_and_ones_own_change_the_next_list(client, oc, db_engine, world, mock_orchestrator):
    ana = world.ids["ana"]
    _limit_person(db_engine, ana, ["main"])
    assert _common(client, id="tienda", name="Tienda").status_code == 201  # para quien tiene «todos»
    oc.step()
    _titled(client, db_engine, mock_orchestrator, ("de-tienda", "tienda"))
    assert set(_listed(client, world.ana)) == {"comun", "de-ana"}
    assert "de-tienda" in _listed(client, world.admi)
    _limit_person(db_engine, ana, None)  # «todos»
    assert set(_listed(client, world.ana)) == {"comun", "de-ana", "de-tienda"}
    # Con uno propio va sin terminal: deja de ver lo de `main`, menos lo suyo, que se sigue leyendo.
    assert client.post(f"/home/users/{ana}/agent", headers=MACHINE, json={}).status_code == 201
    assert set(_listed(client, world.ana)) == {"de-ana", "de-tienda"}
