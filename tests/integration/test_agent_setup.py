"""El agente propio de una persona nueva: se crea cerrado en OpenClaw, se comprueba y se vigila; y los
tres ajustes generales, que no cambian sin confirmación."""

import json
import re
from functools import partial

import pytest
from sqlmodel import Session, select

from fogar_gateway.api.home_routes import close_person_events
from fogar_gateway.db.models import (
    MembershipRecord,
    PersonalAgentRecord,
    UserRecord,
)
from fogar_gateway.services import agent_setup, departures
from fogar_gateway.services.agent_setup import AgentSetup
from fogar_gateway.services.audit import AuditUnavailable
from fogar_gateway.services.departures import _erase_person
from fogar_gateway.services.openclaw import closed_agents
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from tests.fakes.openclaw_config import FakeConfigOpenClaw, down
from tests.integration.conftest import ADMIN_TOKEN
from tests.integration.test_person_agents import PW, _device
from tests.integration.test_person_agents import world as world

MACHINE = {"x-admin-token": ADMIN_TOKEN}
CHAT = ["conversations:read", "conversations:write"]
ISOLATION = "/system/orchestrator/isolation"


@pytest.fixture
def oc(client, mock_orchestrator, world):
    """La app con un OpenClaw falso con configuración; el repaso se llama a mano (`step`)."""
    fake = FakeConfigOpenClaw()
    mock_orchestrator.gateway_info = fake.gateway_info
    client.portal.call(client.app.state.agent_setup_task.cancel)
    fake.setup = AgentSetup(fake, partial(close_person_events, client.app))
    client.app.state.agent_setup = fake.setup
    fake.step = lambda: client.portal.call(fake.setup.step)
    return fake


def _new(client, headers=MACHINE, username="joan", **own):
    return client.post("/home/users", headers=headers, json={
        "username": username, "display_name": "Joan", "password": PW, "own_agent": own})


def _state(client, username="joan") -> tuple[str, str | None]:
    users = client.get("/home/users", headers=MACHINE).json()
    own = next(u for u in users if u["username"] == username)["own_agent"]
    return own["state"], own["reason"]


def _retry(client, user_id: str, headers=MACHINE):
    return client.post(f"/home/users/{user_id}/agent/retry", headers=headers)


# --- alta ---


def test_a_new_person_gets_a_closed_agent_and_nothing_else(client, db_engine, oc):
    r = _new(client)
    assert r.status_code == 201
    joan = r.json()
    assert (joan["agent"], joan["allowed_agents"]) == ("joan", ["joan"])
    assert joan["own_agent"] == {"id": "joan", "state": "pending", "reason": None, "model": None}
    phone = _device(db_engine, "joan-movil", CHAT, joan["id"])
    assert client.post("/conversations", json={}, headers=phone).status_code == 422  # aún no

    assert oc.step() is False
    assert _state(client) == ("ready", None)
    workspace = oc.entries["joan"]["workspace"]
    assert re.fullmatch(r"/srv/oc/workspace-joan-[0-9a-f]{8}", workspace)
    assert oc.entries["joan"] == {
        "name": "Joan", "workspace": workspace, "model": "claude/uno",
        "tools": {"allow": ["web_search", "web_fetch", "tv_*", "ha_*", "reminder_*"],
                  "deny": ["group:runtime", "group:fs", "terminal"], "elevated": {"enabled": False},
                  "fs": {"workspaceOnly": True}},
        "subagents": {"allowAgents": []},
    }
    assert oc.entries["main"] == {"model": "claude/dos"}  # lo de los demás, intacto
    r = client.post("/conversations", json={}, headers=phone)
    assert r.status_code == 201 and r.json()["agent"] == "joan"
    assert oc.step() is False and len(oc.patches) == 1  # ya hecho: no escribe más
    events = client.get("/home/audit", headers=MACHINE).json()
    events = events["events"] if isinstance(events, dict) else events
    rows = [(e["action"], e["outcome"]) for e in events if e["resource_type"] == "agent"]
    assert sorted(rows, key=str) == [("home.agents.state", "ready"), ("home.agents.write", None)]


def test_the_chosen_model_and_id_are_the_ones_written(client, oc):
    assert client.get("/home/users/agent-models", headers=MACHINE).json() == {
        "default": "claude/uno", "models": ["claude/uno", "claude/dos"]}
    assert _new(client, username="joan.p", model="claude/dos").json()["agent"] == "joan-p"
    assert _new(client, username="otra", id="Casa-Otra").json()["agent"] == "casa-otra"
    oc.step()
    assert oc.entries["joan-p"]["model"] == "claude/dos" and "casa-otra" in oc.entries


def test_a_model_openclaw_does_not_use_is_refused(client, oc):
    r = _new(client, model="otro/tres")
    assert (r.status_code, r.json()["detail"]) == (422, "model_not_found")


@pytest.mark.parametrize("extra", [{}, {"own_agent": {}, "allowed_agents": None}, {"own_agent": {}, "agent": "main"}])
def test_whoever_signs_someone_up_chooses_one_thing(client, oc, extra):
    body = {"username": "joan", "display_name": "Joan", "password": PW, **extra}
    assert client.post("/home/users", headers=MACHINE, json=body).status_code == 422


def test_an_owner_does_not_get_one(client, oc):
    r = client.post("/home/users", headers=MACHINE, json={
        "username": "joan", "display_name": "Joan", "password": PW, "role": "owner", "own_agent": {}})
    assert (r.status_code, r.json()["detail"]) == (422, "owner_has_all_agents")


def test_without_terminal_is_for_all_their_agents(client, oc):
    joan = _new(client).json()["id"]
    for change in ({"allowed_agents": None}, {"allowed_agents": ["joan", "main"]},
                   {"agent": None}, {"role": "owner", "allowed_agents": None}):
        r = client.patch(f"/home/users/{joan}", headers=MACHINE, json=change)
        assert r.status_code == 422, change
    r = client.patch(f"/home/users/{joan}", headers=MACHINE, json={"role": "admin", "display_name": "J"})
    assert r.status_code == 200


# --- nombre repetido ---


def test_a_name_openclaw_already_has_signs_nobody_up(client, db_engine, oc):
    oc.touch(joan={"model": "x"})
    r = _new(client)
    assert (r.status_code, r.json()["detail"]) == (409, "agent_name_taken")
    assert _new(client, username="main").json()["detail"] == "agent_name_taken"
    with Session(db_engine) as s:
        assert s.exec(select(UserRecord).where(UserRecord.username == "joan")).first() is None


def test_a_name_fogar_already_uses_signs_nobody_up(client, oc):
    oc.up = False
    assert _new(client).status_code == 201
    r = _new(client, username="otra", id="joan")
    assert (r.status_code, r.json()["detail"]) == (409, "agent_name_taken")


def test_a_foreign_agent_found_later_is_never_adopted_nor_taken_from_the_others(client, oc, world):
    oc.up = False
    joan = _new(client, id="dev").json()["id"]
    oc.up = True
    oc.touch(dev={"model": "x"})
    oc.step()
    assert _state(client) == ("pending", "name_taken")
    assert oc.entries["dev"] == {"model": "x"} and oc.patches == []
    oc.gateway_info.agents = ["main", "dev"]
    r = client.post("/conversations", json={"agent": "dev"}, headers=world.sito)
    assert r.status_code == 201  # sigue siendo de quien lo usaba
    # Al borrar a la persona el nombre se suelta: no era de Fogar.
    assert client.delete(f"/home/users/{joan}", headers=MACHINE).status_code == 204
    assert _new(client, username="luz", id="luz").status_code == 201


@pytest.mark.parametrize("stop", ["down", "no_admin", "unsupported"])
def test_a_name_only_reserved_takes_no_agent_from_anyone(client, oc, world, stop):
    oc.up = False
    _new(client, id="dev")
    oc.up = stop != "down"
    if stop == "no_admin":
        oc.gateway_info.scopes = ["operator.read"]
    if stop == "unsupported":
        oc.config["agents"].pop("entries")
        oc._agents_list = lambda _: {"defaultId": "main", "agents": [{"id": "main"}]}
    oc.step()
    oc.gateway_info.agents = ["main", "dev"]
    assert client.post("/conversations", json={"agent": "dev"}, headers=world.sito).status_code == 201


def test_one_made_by_hand_in_the_usual_folder_is_not_mistaken_for_its_own(client, oc):
    _new(client)
    oc.before_patch = lambda: oc.touch(joan={"workspace": "/srv/oc/workspace-joan"})
    oc.step()
    assert _state(client) == ("pending", "name_taken")


def test_the_name_a_deleted_person_left_is_free_once_openclaw_does_not_have_it(client, oc, ready):
    _erase_person(ready.user)  # como se borraba antes de que hubiera baja
    assert _new(client).json()["detail"] == "agent_name_taken"  # OpenClaw aún lo tiene
    del oc.entries["joan"]
    oc.version += 1
    oc.up = False
    assert _new(client).json()["detail"] == "agent_name_taken"  # sin poder mirarlo, no
    oc.up = True
    assert _new(client).status_code == 201
    oc.step()
    assert _state(client) == ("ready", None)


def test_one_created_by_someone_else_right_before_writing_is_not_adopted(client, oc):
    _new(client)
    oc.before_patch = lambda: oc.touch(joan={"model": "x"})
    oc.step()
    assert _state(client) == ("pending", "name_taken") and oc.entries["joan"] == {"model": "x"}


# --- OpenClaw caído, a medias o cambiando ---


def test_with_openclaw_down_it_waits_and_finishes_later(client, oc):
    oc.up = False
    assert _new(client).status_code == 201
    assert oc.step() is True
    assert _state(client) == ("pending", None)
    oc.up = True
    assert oc.step() is False and _state(client) == ("ready", None)


def test_saved_but_answered_with_an_error_is_recognised_as_its_own(client, oc):
    _new(client)
    oc.after_patch = down()
    assert oc.step() is True
    assert oc.step() is False and _state(client) == ("ready", None)
    assert len(oc.patches) == 1


def test_a_change_of_someone_else_at_the_same_time_is_kept(client, oc):
    _new(client)
    oc.before_patch = lambda: oc.touch(nuevo={"model": "y"})
    assert oc.step() is False
    assert _state(client) == ("ready", None) and oc.entries["nuevo"] == {"model": "y"}


def test_not_ready_until_applied_nor_if_openclaw_offers_more(client, oc):
    _new(client)
    oc.applied = False
    assert oc.step() is True and _state(client) == ("pending", None)
    oc.applied, oc.offered = True, ["web_search", "exec"]
    oc.step()
    assert _state(client) == ("pending", "not_closed")


@pytest.mark.parametrize(("break_it", "reason"), [
    (lambda oc: oc.config["agents"].pop("entries"), "unsupported"),
    (lambda oc: oc.config["agents"].pop("defaults"), "no_model"),
])
def test_what_needs_a_person_says_why_and_stops(client, oc, break_it, reason):
    oc.up = False
    _new(client)
    oc.up = True
    oc._agents_list = lambda _: {"defaultId": "main", "agents": [{"id": "main"}]}
    break_it(oc)
    assert oc.step() is False
    assert _state(client) == ("pending", reason) and oc.patches == []


def test_without_permission_to_configure_openclaw_it_says_so_and_goes_on_when_given(client, oc):
    oc.gateway_info.scopes = ["operator.read"]
    _new(client)
    assert oc.step() is True and _state(client) == ("pending", "no_admin")
    oc.gateway_info.scopes = ["operator.admin"]
    assert oc.step() is False and _state(client) == ("ready", None)


def test_nothing_is_written_without_its_audit_row(client, oc, monkeypatch):
    async def fail(*a, **k):
        raise AuditUnavailable
    monkeypatch.setattr(agent_setup, "audit_required", fail)
    _new(client)
    assert oc.step() is True and oc.patches == []


def test_a_person_deleted_while_it_is_being_created_leaves_it_to_nobody(client, db_engine, oc):
    joan = _new(client).json()["id"]
    def delete() -> None:  # desde el bucle: la ruta no se puede llamar aquí
        with Session(db_engine) as s:
            s.delete(s.get(UserRecord, joan))
            s.commit()
    oc.before_patch = delete
    oc.step()
    with Session(db_engine) as s:
        row = s.get(PersonalAgentRecord, "joan")
        assert (row.user_id, row.state) == (None, "pending")
    assert oc.step() is False


def test_deleting_someone_whose_agent_was_never_created_frees_the_name(client, db_engine, oc, monkeypatch):
    joan = _new(client).json()["id"]
    client.delete(f"/home/users/{joan}", headers=MACHINE)
    oc.step()
    assert "joan" not in oc.entries and _new(client).status_code == 409
    monkeypatch.setattr(departures, "now", lambda: departures.datetime.now(departures.UTC) + departures.KEEP)
    client.portal.call(client.app.state.departures.sweep)
    assert _new(client).status_code == 201 and oc.erased == []
    with Session(db_engine) as s:
        assert s.get(PersonalAgentRecord, "joan").purge_at is None


# --- alguien lo toca en OpenClaw ---


@pytest.fixture
def ready(client, db_engine, oc):
    user = _new(client).json()["id"]
    oc.step()
    oc.user = user
    oc.phone = _device(db_engine, "joan-movil", CHAT, user)
    return oc


OPENED = {"tools": {"profile": "full", "allow": ["exec"], "elevated": {"enabled": True, "allowFrom": {"x": ["*"]}}}}


def test_one_opened_by_hand_stops_and_is_closed_only_when_asked(client, ready):
    ready.touch(joan={**ready.entries["joan"], **OPENED})
    ready.step()
    assert _state(client) == ("pending", "agent_changed")
    assert client.post("/conversations", json={}, headers=ready.phone).status_code == 422
    assert ready.step() is False and len(ready.patches) == 1  # no lo pisa

    assert _retry(client, ready.user).status_code == 202
    ready.step()
    assert _state(client) == ("ready", None)
    assert closed_agents.is_closed(ready.entries["joan"], closed_agents.ALL_GROUPS)


def test_renaming_it_or_changing_its_model_is_not_opening_it(client, ready):
    ready.touch(joan={**ready.entries["joan"], "name": "Otro", "model": "z"})
    ready.step()
    assert _state(client) == ("ready", None)


def test_with_another_folder_it_stops_and_is_still_nobody_elses(client, ready, world):
    ready.touch(joan={**ready.entries["joan"], "workspace": "/otra"})
    ready.step()
    assert _state(client) == ("pending", "workspace_changed")
    _retry(client, ready.user)
    ready.step()
    assert _state(client) == ("pending", "workspace_changed")
    assert client.post("/conversations", json={"agent": "joan"}, headers=world.sito).status_code == 422


def test_a_configuration_without_agents_is_not_that_they_removed_it(client, ready):
    ready.config = {}
    assert ready.step() is True and _state(client) == ("ready", None)


def test_one_removed_from_openclaw_is_created_again_when_asked(client, ready):
    del ready.entries["joan"]
    ready.version += 1
    ready.step()
    assert _state(client) == ("pending", "agent_missing")
    _retry(client, ready.user)
    ready.step()
    assert _state(client) == ("ready", None)


def test_not_being_able_to_look_does_not_stop_anyone(client, ready):
    ready.up = False
    assert ready.step() is True and _state(client) == ("ready", None)
    ready.up, ready.gateway_info.scopes = True, ["operator.read"]
    ready.step()
    assert _state(client) == ("ready", None)


def test_who_can_ask_again(client, ready, world):
    assert _retry(client, ready.user, world.ana).status_code == 403
    assert _retry(client, world.ids["ana"]).status_code == 404
    assert _retry(client, ready.user, world.admi).status_code == 202


def test_an_admin_with_few_agents_still_manages_who_has_only_their_own(client, db_engine, ready, world):
    with Session(db_engine) as s:
        m = s.get(MembershipRecord, (world.ids["admi"], "home"))
        m.agent, m.allowed_agents = "main", json.dumps(["main"])
        s.add(m)
        s.commit()
    assert _new(client, world.admi, username="luz").status_code == 201
    r = client.patch(f"/home/users/{ready.user}", headers=world.admi, json={"display_name": "J"})
    assert r.status_code == 200


# --- los ajustes de todo OpenClaw ---


def test_looking_at_the_settings_changes_nothing(client, oc):
    r = client.get(ISOLATION, headers=MACHINE)
    assert r.json() == {"settings": [
        {"key": "tools.sessions.visibility", "current": "agent", "proposed": "self"},
        {"key": "tools.agentToAgent.enabled", "current": None, "proposed": False},
        {"key": "tools.elevated.enabled", "current": True, "proposed": False},
    ], "applied": True, "home": "not_isolated"}
    for body in ({}, {"confirm": False}):
        r = client.post(ISOLATION, headers=MACHINE, json=body)
        assert (r.status_code, r.json()["detail"]) == (409, {"code": "confirmation_required"})
    assert oc.patches == []


def test_confirmed_it_sets_the_three_and_nothing_else(client, oc):
    oc.config["tools"]["exec"] = {"mode": "full"}
    oc.before_patch = lambda: oc.touch(nuevo={})
    r = client.post(ISOLATION, headers=MACHINE, json={"confirm": True})
    assert r.status_code == 200 and all(s["current"] == s["proposed"] for s in r.json()["settings"])
    assert oc.config["tools"] == {
        "sessions": {"visibility": "self"}, "agentToAgent": {"enabled": False},
        "elevated": {"enabled": False}, "exec": {"mode": "full"}}
    client.post(ISOLATION, headers=MACHINE, json={"confirm": True})
    assert len(oc.patches) == 1


def test_only_who_manages_settings_and_with_a_stable_error(client, oc, world):
    assert client.post(ISOLATION, headers=world.ana, json={"confirm": True}).status_code == 403
    oc.up = False
    for r in (client.get(ISOLATION, headers=MACHINE),
              client.post(ISOLATION, headers=MACHINE, json={"confirm": True})):
        assert (r.status_code, r.json()["detail"]) == (503, "orchestrator_unavailable")


def test_saved_but_not_applied_says_so(client, oc):
    oc.after_patch = OrchestratorRequestError("orchestrator_error", upstream_code="UNAVAILABLE")
    oc.applied = False
    r = client.post(ISOLATION, headers=MACHINE, json={"confirm": True}).json()
    assert all(s["current"] == s["proposed"] for s in r["settings"]) and r["applied"] is False
