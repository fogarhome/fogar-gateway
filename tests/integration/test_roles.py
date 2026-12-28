"""Roles propios (Entrega 2, paso 3): crear, ajustar, asignar y borrar, y que nadie consigue por ahí, ni
por un aparato, ni a través del agente, algo que su rol no le da."""

import json

import pytest
from sqlmodel import Session, select
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from fogar_gateway.api import home_routes, role_routes
from fogar_gateway.db.models import AuditEventRecord, ClientRecord, MembershipRecord, RoleRecord
from fogar_gateway.services.tools import store
from tests.integration.test_auth import PASSWORD, _add_user
from tests.integration.test_person_agents import ADMIN, PW, _device, _limit_person, world  # noqa: F401

FULL = [*ADMIN, "home:control"]
MEMBER = ["house.view", "house.control", "chat"]


@pytest.fixture
def w(client, db_engine, world, admin_headers):  # noqa: F811
    world["joan_id"] = _add_user(db_engine, "joan", "member")
    world["joan"] = _device(db_engine, "joan", FULL, world.joan_id)
    world["machine"] = admin_headers
    return world


def role(client, headers, name, *permissions):
    r = client.post("/home/roles", json={"name": name, "permissions": list(permissions)}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def give(client, w, role_id, who=None, headers=None):
    r = client.patch(f"/home/users/{who or w.joan_id}", json={"role_id": role_id}, headers=headers or w.sito)
    assert r.status_code == 200, r.text
    return r.json()


def joan_with(client, w, *permissions):
    rid = role(client, w.sito, "de Joan", *permissions)
    give(client, w, rid)
    return rid


def denied(r, detail, status=403):
    assert (r.status_code, r.json()["detail"]) == (status, detail), r.text


def me(client, headers):
    return client.get("/auth/me", headers=headers).json()


def test_a_role_from_start_to_end(client, w, db_engine):
    data = client.get("/home/roles", headers=w.sito).json()
    assert [r["id"] for r in data["roles"]] == ["owner", "admin", "member"]
    assert data["roles"][2]["permissions"] == MEMBER and not data["roles"][2]["adjusted"]
    rid = role(client, w.sito, "Equipo", "chat", "chat.groups")
    shown = give(client, w, rid)
    assert (shown["role"], shown["role_id"]) == ("member", rid)
    assert me(client, w.joan)["permissions"] == ["chat", "chat.groups"]
    assert me(client, w.joan)["user"]["role_id"] == rid
    row = next(u for u in client.get("/home/users", headers=w.sito).json() if u["id"] == w.joan_id)
    assert row["role_name"] == "Equipo"
    denied(client.delete(f"/home/roles/{rid}", headers=w.sito), "role_in_use", 409)
    # Vale en la siguiente petición, sin volver a entrar.
    r = client.patch(f"/home/roles/{rid}", json={"permissions": ["chat", "audit"], "name": "Otro"}, headers=w.sito)
    assert r.json()["people"] == 1 and r.json()["name"] == "Otro"
    assert me(client, w.joan)["permissions"] == ["chat", "audit"]
    assert client.get("/home/audit", headers=w.joan).status_code == 200
    # Repetir su `role` no le quita el suyo; `role_id: null`, sí.
    url = f"/home/users/{w.joan_id}"
    assert client.patch(url, json={"role": "member"}, headers=w.sito).json()["role_id"] == rid
    assert client.patch(url, json={"role_id": None}, headers=w.sito).json()["role_id"] is None
    denied(client.get("/home/audit", headers=w.joan), "missing_scope")
    assert client.delete(f"/home/roles/{rid}", headers=w.sito).status_code == 204
    with Session(db_engine) as s:
        rows = s.exec(select(AuditEventRecord).where(AuditEventRecord.action == "home.roles.write")).all()
        details = [json.loads(r.detail) for r in rows if r.effect == "allow" and r.detail]
    assert {"permissions_added": "audit", "permissions_removed": "chat.groups"} in details


def test_only_what_the_role_says(client, w):
    joan_with(client, w, "house.view", "people")
    assert client.get("/home/users", headers=w.joan).status_code == 200
    denied(client.get("/conversations", headers=w.joan), "role_not_allowed")
    denied(client.get("/home/audit", headers=w.joan), "role_not_allowed")
    denied(client.get("/home/pairing", headers=w.joan), "role_not_allowed")
    denied(client.post("/system/restart", headers=w.joan), "role_not_allowed")
    denied(client.post("/home/roles", json={"name": "x", "permissions": []}, headers=w.joan), "role_not_allowed")
    with pytest.raises(WebSocketDisconnect) as e, client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"protocol": 5, "token": next(iter(w.joan.values())).split()[1],
                      "input_mode": "text", "output_mode": ["text"]})
        ws.receive_json()
    assert e.value.code == 4011


def test_a_broken_or_missing_role_gives_nothing(client, w, db_engine):
    rid = joan_with(client, w, "chat", "audit")
    with Session(db_engine) as s:
        s.get(RoleRecord, rid).permissions = "{"
        s.commit()
    assert me(client, w.joan)["permissions"] == []
    denied(client.get("/home/audit", headers=w.joan), "missing_scope")


def test_adjusting_a_builtin_role_and_putting_it_back(client, w):
    r = client.patch("/home/roles/member", json={"permissions": ["chat"]}, headers=w.sito)
    assert r.status_code == 200 and r.json()["adjusted"]
    assert me(client, w.joan)["permissions"] == ["chat"]
    # Los aparatos del hogar no son personas: siguen igual.
    assert client.get("/conversations", headers=w.salon).status_code == 200
    client.patch("/home/roles/admin", json={"permissions": ["people", "roles", "chat"]}, headers=w.sito)
    denied(client.get("/home/audit", headers=w.admi), "role_not_allowed")
    assert "manage" not in me(client, w.admi)["levels"]
    for one in ("member", "admin"):
        assert client.delete(f"/home/roles/{one}", headers=w.sito).status_code == 204
    assert set(me(client, w.joan)["permissions"]) == set(MEMBER)
    assert client.get("/home/audit", headers=w.admi).status_code == 200


def test_what_cannot_be_changed(client, w):
    denied(client.patch("/home/roles/owner", json={"permissions": []}, headers=w.sito), "role_fixed", 422)
    denied(client.delete("/home/roles/owner", headers=w.machine), "role_fixed", 422)
    denied(client.patch("/home/roles/member", json={"name": "X"}, headers=w.sito), "role_name_fixed", 422)
    # Solo un dueño ajusta el de administrador: es como quitar a uno.
    denied(client.patch("/home/roles/admin", json={"permissions": ["chat"]}, headers=w.admi), "owner_only")
    role(client, w.sito, "Equipo", "chat")
    for name in ("equipo", "MIEMBRO"):
        denied(client.post("/home/roles", json={"name": name, "permissions": []}, headers=w.sito), "role_name_taken", 409)
    bad = {"name": "x", "permissions": ["house.open"]}
    denied(client.post("/home/roles", json=bad, headers=w.sito), "invalid_permissions", 422)
    assert client.patch("/home/roles/nada", json={}, headers=w.sito).status_code == 404
    denied(client.patch(f"/home/users/{w.joan_id}", json={"role_id": "nada"}, headers=w.sito), "role_not_found", 422)
    rid = role(client, w.sito, "Otro", "chat")
    body = {"role": "admin", "role_id": rid}
    denied(client.patch(f"/home/users/{w.joan_id}", json=body, headers=w.sito), "role_conflict", 422)


# ── Nadie consigue más de lo que tiene ────────────────────────────────────────


def test_nobody_gives_what_they_lack(client, w):
    strong = role(client, w.sito, "Fuerte", "chat", "audit")
    joan_with(client, w, "chat", "people", "roles", "house.view", "house.control")
    denied(client.post("/home/roles", json={"name": "x", "permissions": ["audit"]}, headers=w.joan), "permissions_not_yours")
    mine = role(client, w.joan, "Suyo", "chat")
    denied(client.patch(f"/home/roles/{mine}", json={"permissions": ["audit"]}, headers=w.joan), "permissions_not_yours")
    denied(client.patch(f"/home/roles/{strong}", json={"permissions": ["chat"]}, headers=w.joan), "beyond_you")
    ana = f"/home/users/{w.ids['ana']}"
    denied(client.patch(ana, json={"role_id": strong}, headers=w.joan), "permissions_not_yours")
    denied(client.patch(ana, json={"role": "admin"}, headers=w.joan), "permissions_not_yours")
    assert give(client, w, mine, w.ids["ana"], w.joan)["role_id"] == mine


def test_nobody_changes_their_own_role(client, w):
    rid = joan_with(client, w, "chat", "people", "roles")
    denied(client.patch(f"/home/roles/{rid}", json={"permissions": ["chat"]}, headers=w.joan), "own_role")
    denied(client.patch(f"/home/users/{w.joan_id}", json={"role_id": None}, headers=w.joan), "own_role")
    other = role(client, w.sito, "Otro", "chat")
    denied(client.patch(f"/home/users/{w.joan_id}", json={"role_id": other}, headers=w.joan), "own_role")


def test_people_without_roles_only_adds_members(client, w):
    joan_with(client, w, *MEMBER, "people")
    rid = role(client, w.sito, "Menos", "chat")
    new = {"display_name": "N", "password": PW, "allowed_agents": None}
    denied(client.post("/home/users", json={**new, "username": "n1", "role_id": rid}, headers=w.joan), "role_not_allowed")
    denied(client.post("/home/users", json={**new, "username": "n2", "role": "admin"}, headers=w.joan), "role_not_allowed")
    assert client.post("/home/users", json={**new, "username": "n3"}, headers=w.joan).status_code == 201
    denied(client.patch(f"/home/users/{w.ids['ana']}", json={"role_id": rid}, headers=w.joan), "role_not_allowed")


def test_a_smaller_role_does_not_touch_who_can_more(client, w):
    joan_with(client, w, "chat", "people", "devices")
    # Ana es miembro: puede tocar la casa y Joan no.
    denied(client.put(f"/home/users/{w.ids['ana']}/password", json={"password": PW}, headers=w.joan), "beyond_you")
    denied(client.post("/home/devices/ana/rotate-key", headers=w.joan), "beyond_you")
    denied(client.delete(f"/home/users/{w.ids['admi']}", headers=w.joan), "owner_only")
    new = {"username": "n", "display_name": "N", "password": PW, "allowed_agents": None}
    denied(client.post("/home/users", json=new, headers=w.joan), "permissions_not_yours")


@pytest.mark.parametrize("scopes", [["home:control"], ["home:read"], ["conversations:write"], None])
def test_a_device_is_not_a_way_around(client, w, db_engine, scopes):
    """Quien solo gestiona aparatos no crea, empareja ni se queda con uno que pueda lo que él no."""
    joan_with(client, w, "devices")
    body = {"name": "x", **({"scopes": scopes} if scopes else {})}
    denied(client.post("/home/devices", json=body, headers=w.joan), "permissions_not_yours")
    denied(client.post("/home/pairing", json=body, headers=w.joan), "permissions_not_yours")
    denied(client.post("/home/devices/salon/rotate-key", headers=w.joan), "beyond_you")
    ok = client.post("/home/devices", json={"name": "y", "scopes": ["tools:provide"]}, headers=w.joan)
    assert ok.status_code == 201
    if scopes:
        url = f"/home/devices/{ok.json()['id']}"
        denied(client.patch(url, json={"scopes": scopes}, headers=w.joan), "permissions_not_yours")


def test_the_ha_bridge_asks_for_the_doors(client, w):
    joan_with(client, w, *MEMBER, "devices")
    body = {"name": "ha", "client_type": "ha", "scopes": ["homeassistant:bridge"]}
    denied(client.post("/home/pairing", json=body, headers=w.joan), "permissions_not_yours")


def test_speaking_through_the_speakers_is_a_permission(client, w, db_engine):
    """#617: quien la tiene habla desde su aparato y ve a cuáles; quien no, no, aunque su aparato la pidiera."""
    joan = _device(db_engine, "joan2", [*FULL, "home:announce"], w.joan_id)

    def say(who, device="nadie"):  # sin permiso no se llega a saber si el aparato existe
        return client.post(f"/home/devices/{device}/say", json={"text": "hola"}, headers=who)

    denied(say(joan), "missing_scope")  # miembro de serie
    joan_with(client, w, *MEMBER)
    denied(say(joan), "missing_scope")
    assert me(client, joan)["levels"] == ["operate"]  # no tenerlo no le quita un nivel
    rid = role(client, w.sito, "Con voz", "house.view", "house.announce")
    give(client, w, rid)
    assert set(me(client, joan)["permissions"]) == {"house.view", "house.announce"}
    denied(say(joan), {"code": "device_not_found"}, 404)
    denied(say(joan, "ana"), {"code": "device_not_allowed"})  # el de otra persona, nunca
    listed = client.get("/home/devices", headers=joan).json()
    assert listed and all(d["user_id"] is None for d in listed)
    denied(say(w.joan), "missing_scope")  # el aparato que no lo pidió entra otra vez


def test_a_home_assistant_that_speaks_asks_for_that_permission(client, w):
    rid = joan_with(client, w, *MEMBER, "devices", "house.open")
    body = {"name": "ha", "client_type": "ha", "scopes": ["homeassistant:bridge", "home:announce"]}
    denied(client.post("/home/pairing", json=body, headers=w.joan), "permissions_not_yours")
    client.patch(f"/home/roles/{rid}", headers=w.sito,
                 json={"permissions": [*MEMBER, "devices", "house.open", "house.announce"]})
    assert client.post("/home/pairing", json=body, headers=w.joan).status_code == 201


def test_editing_a_role_needs_reach_over_its_people(client, w, db_engine):
    rid = role(client, w.sito, "Equipo", "chat")
    give(client, w, rid)
    _limit_person(db_engine, w.ids["admi"], ["a"])  # Joan usa todos los agentes
    denied(client.patch(f"/home/roles/{rid}", json={"permissions": []}, headers=w.admi), "beyond_you")


def test_a_role_that_grows_meanwhile_is_not_given(client, w, db_engine, monkeypatch):
    rid = role(client, w.sito, "Equipo", "chat")
    real = home_routes._lock_person

    def grows(session, *args):
        with Session(db_engine) as s:
            s.get(RoleRecord, rid).permissions = '["chat", "audit"]'
            s.commit()
        real(session, *args)

    monkeypatch.setattr(home_routes, "_lock_person", grows)
    denied(client.patch(f"/home/users/{w.joan_id}", json={"role_id": rid}, headers=w.sito), "role_changed", 409)


def test_a_role_taken_meanwhile_is_not_deleted(client, w, db_engine, monkeypatch):
    rid = role(client, w.sito, "Equipo", "chat")
    real = role_routes.write_lock

    def taken(session):
        session.rollback()
        with Session(db_engine) as s:
            s.get(MembershipRecord, (w.joan_id, "home")).role_id = rid
            s.commit()
        real(session)

    monkeypatch.setattr(role_routes, "write_lock", taken)
    denied(client.delete(f"/home/roles/{rid}", headers=w.sito), "role_changed", 409)


# ── La sesión y el agente ─────────────────────────────────────────────────────


def test_login_keeps_what_was_asked_and_gives_what_the_role_allows(client, w,
                                                                    db_engine):
    rid = joan_with(client, w, "chat")
    local = TestClient(client.app, client=("127.0.0.1", 50000))  # una contraseña no viaja por HTTP de fuera
    r = local.post("/auth/login", json={
        "username": "joan", "password": PASSWORD, "device_name": "Mac", "scopes": ["conversations:write", "home:admin"],
    }).json()
    assert r["permissions"] == ["chat"] and "home:admin" not in r["scopes"]
    headers = {"Authorization": f"Bearer {r['token']}"}
    denied(client.get("/home/audit", headers=headers), "missing_scope")
    with Session(db_engine) as s:
        assert "home:admin" in s.get(ClientRecord, r["client_id"]).scopes
    client.patch(f"/home/roles/{rid}", json={"permissions": ["chat", "audit"]}, headers=w.sito)
    assert client.get("/home/audit", headers=headers).status_code == 200


def test_the_agent_gets_the_role_of_who_speaks(client, w):
    """También en una conversación del hogar, donde quien habla cuenta como `unknown`."""
    joan_with(client, w, "chat")
    assert "ha.entity.act" not in store.speaker_actions("home", None, "joan")
    assert "ha.entity.act" not in store.speaker_actions("home", w.joan_id, None)
    assert store.speaker_actions("home", None, "salon") is None
    assert store.speaker_actions("home", None, "ana") is None


def test_talking_is_not_enough_to_get_a_household_device(client, w):
    """Un aparato del hogar habla como un miembro: el agente toca la casa por él."""
    joan_with(client, w, "chat", "devices")
    denied(client.post("/home/devices", json={"name": "x"}, headers=w.joan), "permissions_not_yours")
    denied(client.post("/home/devices/salon/rotate-key", headers=w.joan), "beyond_you")


def test_who_cannot_touch_the_house_reads_but_does_not_talk_in_its_conversations(client, w):
    """Allí el agente actúa como el hogar, también en una tarea programada o al sumarse a otro turno."""
    joan_with(client, w, "chat")
    assert client.get("/conversations/comun/messages", headers=w.joan).status_code == 200
    denied(client.post("/conversations/comun/messages", json={"text": "x"}, headers=w.joan), "role_not_allowed")
    r = client.post("/v1/chat/completions", headers={**w.joan, "x-fogar-conversation": "comun"},
                    json={"messages": [{"role": "user", "content": "x"}]})
    assert (r.status_code, r.json()) == (403, {"error": "role_not_allowed"})
    with pytest.raises(WebSocketDisconnect) as e, client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"protocol": 5, "token": next(iter(w.joan.values())).split()[1], "conversation": "comun",
                      "input_mode": "text", "output_mode": ["text"]})
        ws.receive_json()
    assert e.value.code == 4011


@pytest.mark.parametrize("change", ["role", "agents", "inactive", "role edited"])
def test_a_code_dies_when_its_opener_can_do_less(client, w, db_engine, change):
    rid = joan_with(client, w, *MEMBER, "status", "devices")
    codes = [client.post("/home/pairing", json={"name": "x"}, headers=w.joan).json()["code"] for _ in range(2)]
    assert client.post("/pair", json={"code": codes[0]}).status_code == 201
    url = f"/home/users/{w.joan_id}"
    if change == "role":
        client.patch(url, json={"role_id": None}, headers=w.sito)
    elif change == "agents":
        _limit_person(db_engine, w.joan_id, ["a"])
    elif change == "inactive":
        client.patch(url, json={"is_active": False}, headers=w.sito)
    else:
        client.patch(f"/home/roles/{rid}", json={"permissions": ["chat", "devices"]}, headers=w.sito)
    assert client.post("/pair", json={"code": codes[1]}).status_code == 400


def test_settings_alone_does_not_lift_the_limits_of_the_house(client, w):
    joan_with(client, w, "house.view", "house.control", "settings")
    denied(client.delete("/home/ha/policies/light.salon", headers=w.joan), "permissions_not_yours")
    denied(client.put("/home/ha/policies/light.salon", json={"mode": "blocked"}, headers=w.joan), "permissions_not_yours")


def test_a_builtin_role_left_as_it_was_is_not_adjusted(client, w):
    client.patch("/home/roles/member", json={"permissions": ["chat"]}, headers=w.sito)
    r = client.patch("/home/roles/member", json={"permissions": MEMBER}, headers=w.sito)
    assert not r.json()["adjusted"]
    assert "read" in me(client, w.joan)["levels"]


def test_a_custom_role_may_change_its_own_password(client, w):
    joan_with(client, w, "house.view")
    body = {"current_password": "no es la suya", "new_password": "una frase nueva y larga"}
    # Pasa la puerta de la acción: lo que falla es el transporte (`testclient` no es local), no el rol.
    denied(client.put("/auth/me/password", json=body, headers=w.joan), "insecure_transport")
