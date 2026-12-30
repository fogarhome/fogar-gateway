"""La baja de personas y agentes: el acceso se corta ya, se recupera como estaba y al vencer se borra todo,
sin dar nunca por borrado lo que OpenClaw no confirma."""

import json
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import (
    ClientRecord,
    ConversationRecord,
    HomeRecord,
    MembershipRecord,
    PersonalAgentRecord,
    UserRecord,
)
from fogar_gateway.services import agent_setup, departures
from fogar_gateway.services.openclaw import closed_agents
from tests.fakes.openclaw_config import down
from tests.integration.test_agent_management import _agents, _common, _patch, _set, _talks
from tests.integration.test_agent_management import common as common
from tests.integration.test_agent_setup import CHAT, MACHINE, _new, _state
from tests.integration.test_agent_setup import oc as oc
from tests.integration.test_agent_setup import ready as ready
from tests.integration.test_person_agents import PW, _device, _limit_device, _limit_person
from tests.integration.test_person_agents import world as world


@pytest.fixture
def later(client, monkeypatch):
    """Pasan `days` y se hace el repaso."""
    def go(days: float) -> None:
        at = departures.datetime.now(departures.UTC) + timedelta(days=days)
        monkeypatch.setattr(departures, "now", lambda: at)
        client.portal.call(client.app.state.departures.sweep)
    return go


def _user(client, user_id: str) -> dict:
    return next(u for u in client.get("/home/users", headers=MACHINE).json() if u["id"] == user_id)


def _bye(client, path: str, headers=MACHINE) -> None:
    r = client.delete(f"/home/{path}", headers=headers)
    assert r.status_code == 204, r.text


def _back(client, path: str, headers=MACHINE):
    return client.post(f"/home/{path}/recover", headers=headers)


def _chat(db_engine, device: str, agent: str, owner: str | None = None) -> str:
    with Session(db_engine) as s:
        row = ConversationRecord(client_id=device, owner_user_id=owner, agent=agent, kind="created",
                                 session_key=f"agent:{agent}:fogar-{device}-{owner}")
        s.add(row)
        s.commit()
        return row.id


def _chats(db_engine) -> set[str]:
    with Session(db_engine) as s:
        return set(s.exec(select(ConversationRecord.id)).all())


# --- una persona ---


def test_a_person_who_leaves_is_out_at_once_and_comes_back_as_they_were(client, db_engine, oc, ready):
    before = _user(client, ready.user)
    before["own_agent"]["model"] = "claude/uno"  # el que tenía de verdad, ya apuntado
    entry = dict(oc.entries["joan"])
    phone = _device(db_engine, "joan-tablet", CHAT, ready.user)
    assert _talks(client, phone) == 201
    _bye(client, f"users/{ready.user}")
    assert client.get("/auth/me", headers=phone).status_code == 401
    gone = _user(client, ready.user)
    assert not gone["is_active"] and gone["private_conversations"] == 1 and gone["own_agent"]["reason"] == "removing"
    kept = departures.datetime.fromisoformat(gone["purge_at"]) - departures.datetime.fromisoformat(gone["left_at"])
    assert kept == timedelta(days=30)
    oc.step()
    assert "joan" not in oc.entries and _user(client, ready.user)["own_agent"]["reason"] == "removed"
    assert oc.step() is False
    # Repetirlo no mueve la fecha; el nombre sigue ocupado.
    _bye(client, f"users/{ready.user}")
    assert _user(client, ready.user)["purge_at"] == gone["purge_at"]
    assert _new(client).json()["detail"] == "username_taken"
    assert _new(client, username="otra", id="joan").json()["detail"] == "agent_name_taken"

    assert _back(client, f"users/{ready.user}").status_code == 200
    oc.step()
    assert oc.entries["joan"] == entry  # cerrado, con su carpeta
    assert _user(client, ready.user) == before
    assert client.get("/auth/me", headers=phone).status_code == 401  # su llave de antes, no


def test_someone_leaving_can_only_be_recovered(client, oc, ready):
    _bye(client, f"users/{ready.user}")
    for call in (
        lambda: client.patch(f"/home/users/{ready.user}", headers=MACHINE, json={"is_active": True}),
        lambda: client.put(f"/home/users/{ready.user}/password", headers=MACHINE, json={"password": PW}),
        lambda: client.post(f"/home/users/{ready.user}/agent/retry", headers=MACHINE),
        lambda: client.post(f"/home/users/{ready.user}/agent", headers=MACHINE, json={}),
        lambda: _back(client, "agents/joan"),
    ):
        r = call()
        assert (r.status_code, r.json()["detail"]) == (409, "user_leaving")


def test_with_openclaw_down_the_access_is_cut_and_the_agent_waits(client, oc, ready):
    oc.up = False
    _bye(client, f"users/{ready.user}")
    assert oc.step() is True and _user(client, ready.user)["own_agent"]["reason"] == "removing"
    oc.up = True
    oc.step()
    assert "joan" not in oc.entries


def test_after_thirty_days_nothing_is_left(client, db_engine, oc, ready, later):
    workspace = oc.entries["joan"]["workspace"]
    phone = _device(db_engine, "joan-tablet", CHAT, ready.user)
    assert _talks(client, phone) == 201
    _bye(client, f"users/{ready.user}")
    oc.step()
    later(29.9)
    assert _user(client, ready.user) and oc.erased == []
    later(30.1)
    assert oc.erased == [workspace] and "joan" not in oc.entries
    with Session(db_engine) as s:
        assert s.get(UserRecord, ready.user) is None
        assert s.exec(select(ConversationRecord).where(ConversationRecord.agent == "joan")).all() == []
    assert "joan" not in _agents(client)
    later(60)
    assert oc.erased == [workspace]
    # Ese id ya no lo admite OpenClaw: quien vuelva a llamarse igual recibe otro.
    again = _new(client).json()
    assert again["agent"] == "joan-2"
    assert _new(client, username="otra", id="joan").json()["detail"] == "agent_name_taken"
    oc.step()
    assert _state(client) == ("ready", None)


def test_too_late_to_recover(client, oc, ready, monkeypatch):
    _bye(client, f"users/{ready.user}")
    monkeypatch.setattr(departures, "now", lambda: departures.datetime.now(departures.UTC) + timedelta(days=31))
    r = _back(client, f"users/{ready.user}")
    assert (r.status_code, r.json()["detail"]) == (409, "too_late")


def test_nobody_is_erased_while_openclaw_keeps_something_of_theirs(client, db_engine, oc, ready, later):
    phone = _device(db_engine, "joan-tablet", CHAT, ready.user)
    assert _talks(client, phone) == 201
    _chat(db_engine, "joan-tablet", "main", ready.user)
    delete = client.app.state.departures._deletion.delete = AsyncMock(return_value="orchestrator_unavailable")
    _bye(client, f"users/{ready.user}")
    oc.step()
    oc.up = False
    later(31)
    assert _user(client, ready.user) and not delete.called  # su agente, antes
    oc.up = True
    later(31)
    assert oc.erased and _user(client, ready.user)  # la de `main` no se confirmó
    delete.return_value = None
    later(31)
    assert ready.user not in [u["id"] for u in client.get("/home/users", headers=MACHINE).json()]
    assert {c.args[0].agent for c in delete.call_args_list} == {"main"}


@pytest.mark.parametrize("done", [False, True])
def test_an_erase_without_an_answer_is_finished_later(client, oc, ready, later, done):
    """Haya acabado o no: quitada la entrada, OpenClaw ya no deja volver a ponerla."""
    _bye(client, f"users/{ready.user}")
    oc.step()
    if done:
        oc.after_erase = down()
    oc.stuck = not done
    later(31)
    assert _user(client, ready.user)["own_agent"]["reason"] == "erasing"
    # Pedir que lo reintente, o que OpenClaw retire el permiso entre medias, no olvida que ya empezó.
    assert client.post("/home/agents/joan/retry", headers=MACHINE).status_code == 202
    oc.gateway_info.scopes = ["operator.read"]
    later(31)
    oc.gateway_info.scopes = ["operator.admin"]
    oc.step()
    assert _user(client, ready.user)["own_agent"]["reason"] == "erasing"
    oc.stuck = False
    later(31)
    assert len(oc.erased) == 1
    assert ready.user not in [u["id"] for u in client.get("/home/users", headers=MACHINE).json()]


def test_another_agent_in_its_place_is_never_touched(client, db_engine, oc, ready, later):
    _bye(client, f"users/{ready.user}")
    oc.touch(joan={"workspace": "/srv/otra", "model": "x"})
    oc.step()
    assert _user(client, ready.user)["own_agent"]["reason"] == "workspace_changed"
    later(31)
    assert oc.entries["joan"] == {"workspace": "/srv/otra", "model": "x"} and oc.erased == []
    with Session(db_engine) as s:
        assert s.get(UserRecord, ready.user) is None  # su cuenta se va igual


def test_once_the_other_agent_is_gone_the_folder_goes_too(client, oc, ready, later):
    workspace = oc.entries["joan"]["workspace"]
    _bye(client, f"users/{ready.user}")
    oc.touch(joan={"workspace": "/srv/otra", "model": "x"})
    oc.step()
    del oc.entries["joan"]
    oc.version += 1
    later(31)
    assert oc.erased == [workspace]


def test_a_changed_workspace_seen_long_ago_keeps_nothing_while_openclaw_is_down(client, oc, ready, later):
    _bye(client, f"users/{ready.user}")
    oc.touch(joan={"workspace": "/srv/otra", "model": "x"})
    oc.step()
    oc.up = False
    later(31)
    assert _user(client, ready.user)  # sin poder mirarlo no se da por hecho


def test_leaving_right_while_the_agent_is_being_created_removes_it(client, oc):
    joan = _new(client).json()["id"]
    oc.before_patch = lambda: _leave_now(client, joan)
    oc.step()
    assert "joan" in oc.entries
    oc.step()
    assert "joan" not in oc.entries and _user(client, joan)["own_agent"]["reason"] == "removed"


def _leave_now(client, user_id: str) -> None:
    """Como la ruta, sin pasar por ella: el paso ya ocupa el bucle de la app."""
    with Session(departures.get_engine()) as s:
        user = s.get(UserRecord, user_id)
        user.is_active, user.purge_at = False, departures.now() + departures.KEEP
        own = departures.of_person(s, user_id)
        departures.leave(own, user.purge_at)
        s.add(user)
        s.add(own)
        s.commit()


def test_the_erase_waits_until_openclaw_applies_the_entry(client, oc, ready, later, monkeypatch):
    _bye(client, f"users/{ready.user}")
    oc.step()
    oc.applied = False
    monkeypatch.setattr(agent_setup, "APPLY_TRIES", 1)
    later(31)
    assert oc.erased == []
    oc.applied = True
    later(31)
    assert len(oc.erased) == 1


def test_one_that_fails_does_not_keep_the_others(client, common, ready, later, monkeypatch):
    _bye(client, "agents/cocina")
    _bye(client, f"users/{ready.user}")
    common.step()
    real = departures._burn
    monkeypatch.setattr(departures, "_burn", lambda a: 1 / 0 if a == "cocina" else real(a))
    later(31)
    assert ready.user not in [u["id"] for u in client.get("/home/users", headers=MACHINE).json()]
    assert "cocina" in _agents(client)


def test_a_common_agent_with_another_in_its_place_does_not_keep_anyone(client, db_engine, common, ready, later):
    client.patch(f"/home/users/{ready.user}", headers=MACHINE, json={"allowed_agents": ["joan", "cocina"]})
    _device(db_engine, "joan-tablet", CHAT, ready.user)
    _chat(db_engine, "joan-tablet", "cocina", ready.user)
    _bye(client, "agents/cocina")
    _bye(client, f"users/{ready.user}")
    common.touch(cocina={"workspace": "/srv/otra", "model": "x"})
    common.step()
    later(31)
    assert ready.user not in [u["id"] for u in client.get("/home/users", headers=MACHINE).json()]
    assert common.entries["cocina"] == {"workspace": "/srv/otra", "model": "x"}


def test_a_list_added_by_hand_does_not_keep_the_agent_in(client, oc, ready):
    oc.touch(joan={**oc.entries["joan"], "skills": ["una"], "heartbeat": {"days": ["lunes"]}})
    _bye(client, f"users/{ready.user}")
    oc.step()
    assert "joan" not in oc.entries


def test_only_an_owner_takes_an_admin_out_and_brings_them_back(client, world, oc):
    assert client.delete(f"/home/users/{world.ids['admi']}", headers=world.ana).status_code == 403
    _bye(client, f"users/{world.ids['admi']}", world.sito)
    assert _back(client, f"users/{world.ids['admi']}", world.ana).status_code == 403
    assert _back(client, f"users/{world.ids['admi']}", world.sito).status_code == 200


# --- un agente ---


def test_a_common_agent_leaves_everyone_and_comes_back(client, db_engine, common, world):
    _limit_person(db_engine, world.ids["ana"], ["cocina", "main"])
    _set(db_engine, MembershipRecord, (world.ids["ana"], "home"), agent="cocina")
    common.touch(cocina={**common.entries["cocina"], "model": "claude/dos"})
    entry = dict(common.entries["cocina"])
    chat = _chat(db_engine, "salon", "cocina")
    client.portal.call(client.app.state.conversations.load)
    _bye(client, "agents/cocina")
    assert _talks(client, world.sito, "cocina") == _talks(client, world.salon, "cocina") == 422
    assert _talks(client, world.ana) == 201  # la atiende otro de los suyos
    common.step()
    a = _agents(client)["cocina"]
    assert "cocina" not in common.entries and a["reason"] == "removed" and a["purge_at"] and not a["with_person"]
    assert a["people"] == [] and a["household"] is False
    # Su sesión sigue en la carpeta: borrar el chat ahora diría que no queda nada, y no sería verdad.
    r = client.delete(f"/conversations/{chat}", headers=MACHINE)
    assert r.status_code in (403, 409) and chat in _chats(db_engine)
    failure = client.portal.call(
        client.app.state.conversation_deletion.delete,
        client.app.state.conversations.index.get(f"agent:cocina:fogar-salon-{None}".lower()), AsyncMock())
    assert failure == "agent_leaving" and chat in _chats(db_engine)
    assert _patch(client, "cocina", name="X").json()["detail"] == "agent_leaving"
    assert _common(client).json()["detail"] == "agent_name_taken"

    assert _back(client, "agents/cocina").status_code == 202
    common.step()
    assert common.entries["cocina"] == entry  # también el modelo que tenía
    assert _talks(client, world.salon, "cocina") == _talks(client, world.ana, "cocina") == 201


def test_erasing_a_common_agent_takes_every_chat_with_it_and_its_name(client, db_engine, common, world, later):
    _limit_person(db_engine, world.ids["ana"], ["cocina", "main"])
    _limit_device(db_engine, "salon", ["cocina", "main"])
    private = _chat(db_engine, "ana", "cocina", world.ids["ana"])
    house, other = _chat(db_engine, "salon", "cocina"), _chat(db_engine, "salon", "main")
    _bye(client, "agents/cocina")
    common.step()
    later(31)
    left = _chats(db_engine)
    assert other in left and not {private, house} & left
    with Session(db_engine) as s:
        assert json.loads(s.get(MembershipRecord, (world.ids["ana"], "home")).allowed_agents) == ["main"]
        assert json.loads(s.get(ClientRecord, "salon").allowed_agents) == ["main"]
        assert s.get(PersonalAgentRecord, "cocina").reason == "purged"
    # Si alguien crea uno así en OpenClaw, es suyo.
    common.touch(cocina={"model": "x"})
    assert _agents(client)["cocina"]["kind"] == "unmanaged"


def test_nobody_is_given_an_agent_that_is_leaving(client, db_engine, common, world):
    _limit_person(db_engine, world.ids["ana"], ["cocina", "main"])
    _bye(client, "agents/cocina")

    def given(path: str, **body) -> str | int:
        r = client.request("POST" if path in ("users", "devices") else "PATCH", f"/home/{path}".rstrip("/"),
                           headers=MACHINE, json=body)
        return r.status_code if r.is_success else r.json()["detail"]

    ana = f"users/{world.ids['ana']}"
    assert given("", agent="cocina") == given(ana, agent="cocina") == given(ana, allowed_agents=["cocina"]) \
        == given("devices/salon", allowed_agents=["main", "cocina"]) == given("devices/salon", default_agent="cocina") \
        == given("devices", name="X", allowed_agents=["cocina"], default_agent="cocina") \
        == given("users", username="eva", display_name="Eva", password=PW, agent="main",
                 allowed_agents=["cocina", "main"]) \
        == "agent_leaving"
    assert given(ana, agent="main", allowed_agents=["main", "cocina"]) == 200  # donde ya estaba, sigue: por si vuelve


def test_an_agent_someone_depends_on_stays(client, db_engine, common, world):
    def why():
        stays = _agents(client)["cocina"]["stays"]
        r = client.delete("/home/agents/cocina", headers=MACHINE)
        if stays is None:
            return r.status_code
        assert (r.status_code, r.json()["detail"]) == (409, stays["reason"])
        return stays["reason"], stays["name"]

    _set(db_engine, HomeRecord, "home", agent="cocina")
    assert why() == ("agent_of_home", None)
    _set(db_engine, HomeRecord, "home", agent=None)
    common.gateway_info.default_agent_id = "cocina"
    assert why() == ("agent_default", None)
    common.gateway_info.default_agent_id = "main"
    _limit_person(db_engine, world.ids["ana"], ["cocina"])
    with Session(db_engine) as s:
        name = s.get(UserRecord, world.ids["ana"]).display_name
    assert why() == ("agent_only_of_person", name)
    _limit_person(db_engine, world.ids["ana"], ["cocina", "main"])
    _limit_device(db_engine, "salon", ["cocina"])
    assert why()[0] == "agent_only_of_device"
    # A uno personal le valen solo los que además tiene su persona.
    _limit_device(db_engine, "salon", None)
    _limit_device(db_engine, "ana", ["cocina", "otro"])
    assert why()[0] == "agent_only_of_device"
    _limit_device(db_engine, "ana", None)
    _limit_device(db_engine, "salon", None)
    assert why() == 204


def test_someone_keeps_talking_to_their_other_agent_when_their_own_leaves(client, db_engine, common, ready):
    r = client.delete("/home/agents/joan", headers=MACHINE)
    assert (r.status_code, r.json()["detail"]) == (409, "agent_only_of_person")
    r = client.patch(f"/home/users/{ready.user}", headers=MACHINE, json={"allowed_agents": ["joan", "cocina"]})
    assert r.status_code == 200, r.text
    phone = _device(db_engine, "joan-tablet", CHAT, ready.user)
    _bye(client, "agents/joan")
    common.step()
    user = _user(client, ready.user)
    assert user["is_active"] and user["own_agent"] is None and user["agent"] == "cocina"
    assert _talks(client, phone) == 201 and _talks(client, phone, "joan") == 422
    # Mientras, le dieron uno con terminal: el suyo no vuelve hasta que se lo quiten.
    client.patch(f"/home/users/{ready.user}", headers=MACHINE, json={"allowed_agents": ["main", "cocina"]})
    r = _back(client, "agents/joan")
    assert (r.status_code, r.json()["detail"]) == (422, "own_agent_only")
    client.patch(f"/home/users/{ready.user}", headers=MACHINE, json={"allowed_agents": ["cocina"]})
    assert _back(client, "agents/joan").status_code == 202
    common.step()
    user = _user(client, ready.user)
    assert user["agent"] == "joan" and sorted(user["allowed_agents"]) == ["cocina", "joan"]
    assert _talks(client, phone) == 201


def test_whoever_cannot_use_all_agents_removes_no_common_one(client, db_engine, common, world):
    _limit_person(db_engine, world.ids["admi"], ["main", "cocina"])
    r = client.delete("/home/agents/cocina", headers=world.admi)
    assert (r.status_code, r.json()["detail"]) == (403, "agents_not_yours")
    assert client.delete("/home/agents/main", headers=MACHINE).json()["detail"] == "agent_not_managed"


def test_a_removal_that_fails_after_saving_is_read_again(client, common):
    common.after_patch = down()
    _bye(client, "agents/cocina")
    common.step()
    common.step()
    assert "cocina" not in common.entries and _agents(client)["cocina"]["reason"] == "removed"
    assert closed_agents.entries(common.config)["main"]


async def test_leaving_stops_what_is_running():
    from types import SimpleNamespace as N

    def channel(owner, by, queued=0):
        c = N(pending_messages=lambda: [N(id="m1", by_client_id=by), N(id="m2", by_client_id="otro")],
              withdraw=AsyncMock(), conversation=N(owner_user_id=owner), current_turn=by and N(by_client_id=by), cancel=AsyncMock())
        c.cancel_head = AsyncMock(side_effect=[True] * queued + [False])
        return c

    theirs, house, others = channel("ana", "ana-pc", 2), channel(None, "ana-movil"), channel(None, "salon")
    approvals = N(close_conversation=AsyncMock())
    approvals.close_conversation = lambda c: closed.append(c)
    closed: list = []
    await departures.stop_turns(
        N(channels=lambda: [theirs, house, others]), approvals, lambda c: c.owner_user_id == "ana",
        frozenset({"ana-pc", "ana-movil"}))
    assert theirs.cancel.await_count == 1 and theirs.cancel_head.await_count == 3 and closed == [theirs.conversation]
    house.withdraw.assert_awaited_once_with("m1")
    assert not others.withdraw.called
    assert house.cancel.await_count == 1 and not house.cancel_head.called and not others.cancel.called
