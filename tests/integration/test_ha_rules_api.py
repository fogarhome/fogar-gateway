"""`/home/ha/rules`: quién pone y quita reglas de la casa, a quién alcanzan y que valen en la petición
siguiente, desde la app, por el agente y para los aparatos del hogar."""

import json

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from fogar_gateway.api import ha_rules_routes
from fogar_gateway.db.models import (
    AuditEventRecord,
    ClientRecord,
    HaRuleRecord,
    MembershipRecord,
    PersonalAgentRecord,
    UserRecord,
)
from fogar_gateway.services.authz import Actor
from fogar_gateway.services.departures import _erase_person
from fogar_gateway.services.tools import store
from tests.integration.test_ha_control_api import _act, _state, house, ready  # noqa: F401 — fixtures
from tests.integration.test_ha_home_api import _until
from tests.integration.test_person_agents import _device, world  # noqa: F401
from tests.integration.test_roles import FULL, denied, give, role, w  # noqa: F401

URL = "/home/ha/rules"


@pytest.fixture
def h(client, w, db_engine, ready):  # noqa: F811
    """La casa lista y, además de las personas de `w`, un admin y una tele con `home:control`."""
    w["jefe"] = _device(db_engine, "jefe", FULL, w.ids["admi"])
    w["tele"] = _device(db_engine, "tele", ["conversations:write", "home:control"], None)
    w["duena"] = _device(db_engine, "duena", FULL, w.ids["sito"])
    w["house"] = ready
    return w


def _again(fake):
    """La copia, otra vez entera con los datos de ahora."""

    async def go():
        fake.home.tunnel_closed(fake.owner, "prueba")
        fake.open()
        await _until(lambda: fake.home.status == "ready")

    return go


def put(client, headers, effect="deny", target="domain", **fields):
    if target == "domain":
        fields.setdefault("domain", "light")
    return client.post(URL, json={"target": target, "effect": effect, **fields}, headers=headers)


def ok(r) -> dict:
    assert r.status_code == 201, r.text
    return r.json()


def light(client, headers) -> tuple[int, str | None]:
    r = _act(client, headers, "light.salon", "turn_on")
    return r.status_code, r.json()["detail"].get("reason") if r.status_code != 200 else None


NO = (403, "house_rule")


def test_a_rule_from_start_to_end(client, h, db_engine):
    assert light(client, h.joan) == (200, None)
    row = ok(put(client, h.sito, user_id=h.joan_id))
    assert row["people"] == [h.joan_id] and row["household"] is False
    assert (row["user_id"], row["role"], row["target"], row["domain"]) == (h.joan_id, None, "domain", "light")
    assert light(client, h.joan) == NO and light(client, h.tele) == (200, None)
    controls = client.get("/home/ha/controls", headers=h.joan).json()["entities"]["light.salon"]
    assert {(c["decision"], c["reason"]) for c in controls} == {("deny", "house_rule")}  # se ve, no se toca
    assert client.get(URL, headers=h.sito).json() == {"rules": [row]}
    assert client.delete(f"{URL}/{row['id']}", headers=h.sito).status_code == 204
    assert light(client, h.joan) == (200, None)
    assert client.delete(f"{URL}/{row['id']}", headers=h.sito).status_code == 404
    with Session(db_engine) as s:
        rows = s.exec(select(AuditEventRecord).where(AuditEventRecord.resource_type == "ha_rule")).all()
        assert [(r.action, r.resource_id, r.target) for r in rows] == [
            ("home.roles.write", row["id"], "+deny domain:light"), ("home.roles.write", row["id"], "-deny domain:light")]
        assert json.loads(rows[0].detail) == {"subject": f"person:{h.joan_id}"}


def test_the_role_member_reaches_the_household_and_the_person_wins(client, h):
    row = ok(put(client, h.sito, role="member"))
    assert row["household"] is True and set(row["people"]) == {h.ids["ana"], h.joan_id}
    assert light(client, h.joan) == NO and light(client, h.tele) == NO
    assert light(client, h.duena) == (200, None) and light(client, h.jefe) == (200, None)
    ok(put(client, h.sito, "allow", user_id=h.joan_id))
    assert light(client, h.joan) == (200, None)
    ok(put(client, h.sito, role="admin"))
    assert light(client, h.jefe) == NO


def test_a_custom_role_and_deleting_who_had_the_rule(client, h, db_engine):
    rid = role(client, h.sito, "Niños", "house.view", "house.control", "chat")
    ok(put(client, h.sito, role=rid))
    ok(put(client, h.sito, user_id=h.joan_id, domain="lock"))
    give(client, h, rid)
    assert light(client, h.joan) == NO
    give(client, h, None)
    assert light(client, h.joan) == (200, None)
    assert client.delete(f"/home/roles/{rid}", headers=h.sito).status_code == 204
    assert client.delete(f"/home/users/{h.joan_id}", headers=h.sito).status_code == 204
    _erase_person(h.joan_id)
    with Session(db_engine) as s:
        assert s.exec(select(HaRuleRecord)).all() == []


def test_the_same_rule_twice_is_refused(client, h, db_engine):
    ok(put(client, h.sito, user_id=h.joan_id))
    denied(put(client, h.sito, user_id=h.joan_id), "rule_exists", 409)
    denied(put(client, h.sito, "allow", user_id=h.joan_id), "rule_exists", 409)
    ok(put(client, h.sito, role="member"))
    with Session(db_engine) as s, pytest.raises(IntegrityError):  # y la base tampoco la deja
        s.add(HaRuleRecord(builtin="member", target="domain", domain="light", effect="allow"))
        s.commit()


def test_an_entity_is_kept_by_its_inner_id(client, h, db_engine):
    row = ok(put(client, h.sito, target="entity", entity_id="light.salon", user_id=h.joan_id))
    inner = client.app.state.ha_home.entity("light.salon")["registry_id"]
    assert row["entity_id"] == "light.salon" and row["registry_id"] == inner
    denied(put(client, h.sito, target="entity", entity_id="light.nada", user_id=h.joan_id), {"code": "entity_not_found"}, 404)


@pytest.mark.parametrize(("body", "field"), [
    ({"target": "domain", "domain": "nevera"}, "domain"), ({"target": "area", "area_id": "nada"}, "area_id"),
    ({"target": "device", "device_id": "nada"}, "device_id"), ({"target": "area"}, "target"),
    ({"target": "all", "domain": "light"}, "target"), ({"target": "domain", "domain": "light", "effect": "x"}, "effect"),
    ({"target": "raro"}, "target"), ({"target": "all", "registry_id": "r"}, "body"),
])
def test_a_rule_must_name_something_that_exists(client, h, body, field):
    r = client.post(URL, json={"effect": "deny", "user_id": h.joan_id, **body}, headers=h.sito)
    assert r.status_code == 422 and r.json()["detail"]["field"] == field, r.text


def test_the_subject_is_one_and_never_an_owner(client, h):
    for who in ({}, {"user_id": h.joan_id, "role": "member"}):
        assert put(client, h.sito, **who).json()["detail"]["field"] == "subject"
    denied(put(client, h.sito, user_id=h.ids["sito"]), "owner_has_no_rules", 422)
    denied(put(client, h.sito, role="owner"), "owner_has_no_rules", 422)
    assert put(client, h.sito, user_id="nadie").status_code == 404
    assert put(client, h.sito, role="nadie").status_code == 404


def test_the_rules_left_on_who_becomes_an_owner_do_not_count(client, h, db_engine):
    row = ok(put(client, h.sito, user_id=h.joan_id))
    with Session(db_engine) as s:
        s.get(MembershipRecord, (h.joan_id, "home")).role = "owner"
        s.commit()
    assert light(client, h.joan) == (200, None)
    assert client.get(URL, headers=h.sito).json()["rules"][0]["people"] == []
    denied(client.delete(f"{URL}/{row['id']}", headers=h.jefe), "owner_only")


def test_who_may_change_whose_rules(client, h):
    assert client.get(URL, headers=h.joan).status_code == 403
    assert put(client, h.joan, role="member").status_code == 403
    mine = ok(put(client, h.sito, user_id=h.ids["admi"], domain="lock"))
    denied(put(client, h.jefe, user_id=h.ids["admi"]), "own_role")
    denied(client.delete(f"{URL}/{mine['id']}", headers=h.jefe), "own_role")
    denied(put(client, h.jefe, role="admin"), "owner_only")
    assert client.delete(f"{URL}/{mine['id']}", headers=h.sito).status_code == 204
    ok(put(client, h.jefe, role="member"))  # un administrador sin reglas, a los miembros
    ok(put(client, h.machine, role="admin"))


def test_who_is_restricted_gives_nothing_over_the_house(client, h):
    keep = ok(put(client, h.sito, role="member"))
    ok(put(client, h.sito, role="admin", domain="lock"))
    denied(client.delete(f"{URL}/{keep['id']}", headers=h.jefe), "beyond_you")
    denied(put(client, h.jefe, "allow", user_id=h.joan_id), "beyond_you")
    denied(client.put("/home/ha/policies/light.salon", json={"mode": "everyday"}, headers=h.jefe), "permissions_not_yours")
    denied(client.post("/home/devices", json={"name": "x", "scopes": ["home:control"]}, headers=h.jefe), "permissions_not_yours")
    denied(client.post("/home/pairing", json={"scopes": ["home:control"]}, headers=h.jefe), "permissions_not_yours")


def test_lifting_a_rule_needs_the_house(client, h):
    """Con «Roles» y sin «Controlar la casa» no se le quita a nadie una prohibición."""
    empty = role(client, h.sito, "vacío", "chat")
    ban = ok(put(client, h.sito, role=empty))
    give(client, h, role(client, h.sito, "gestor", "chat", "roles", "people"))
    denied(client.delete(f"{URL}/{ban['id']}", headers=h.joan), "permissions_not_yours")
    denied(put(client, h.joan, "allow", "all", role=empty), "permissions_not_yours")
    ok(put(client, h.joan, role=empty, domain="lock"))


def test_a_code_opened_before_the_rule_is_no_longer_good(client, h):
    code = client.post("/home/pairing", json={"scopes": ["conversations:write"]}, headers=h.jefe).json()["code"]
    ok(put(client, h.sito, role="admin"))
    assert client.post("/pair", json={"code": code, "name": "x"}).status_code in (400, 403, 404)


def test_who_is_restricted_reads_the_home_conversation_but_does_not_write(client, h):
    ok(put(client, h.sito, user_id=h.joan_id))
    assert client.get("/conversations/comun/messages", headers=h.joan).status_code == 200
    denied(client.post("/conversations/comun/messages", json={"text": "x"}, headers=h.joan), "role_not_allowed")
    # Con las mismas prohibiciones que un miembro, sí.
    other = ok(put(client, h.sito, role="member", domain="lock"))
    r = client.post("/conversations/comun/messages", json={"text": "x"}, headers=h.ana)
    assert r.status_code != 403, (r.text, other)


def test_the_agent_and_the_approver_get_the_rules_of_now(client, h):
    ok(put(client, h.sito, user_id=h.joan_id))
    ok(put(client, h.sito, role="member", domain="lock"))
    ok(put(client, h.sito, role="admin", domain="cover"))
    own = store.speaker_rules("home", h.joan_id)
    assert [r.domain for r in own.own] == ["light"] and [r.domain for r in own.role] == ["lock"]
    home = store.speaker_rules("home", None)  # la conversación del hogar: como un miembro
    assert home.own == () and [r.domain for r in home.role] == ["lock"]
    assert store.speaker_rules("home", h.ids["sito"]) is None
    who = Actor("person", "admin", "home", h.ids["admi"], "jefe", frozenset(), "http", "t")
    assert [r.domain for r in store.actor_now(who).rules.role] == ["cover"]
    tele = Actor("unknown", "member", "home", None, "tele", frozenset(), "http", "t")
    assert [r.domain for r in store.actor_now(tele).rules.role] == ["lock"]


def test_a_rule_that_cannot_be_read_forbids_everything(client, h, db_engine):
    ok(put(client, h.sito, user_id=h.joan_id, domain="lock"))
    ok(put(client, h.sito, "allow", "all", user_id=h.joan_id))
    assert light(client, h.joan) == (200, None)
    with Session(db_engine) as s:
        s.exec(select(HaRuleRecord).where(HaRuleRecord.effect == "deny")).one().effect = "quizá"
        s.commit()
    assert light(client, h.joan) == NO


def test_the_open_streams_of_who_it_reaches_are_cut(client, h, db_engine, monkeypatch):
    with Session(db_engine) as s:
        household = s.exec(select(ClientRecord.id).where(ClientRecord.user_id.is_(None))).all()
    reached = {"joan", "ana", *household}
    assert {"salon", "tele"} <= reached
    cut = []
    monkeypatch.setattr(ha_rules_routes, "close_client_events", lambda app, d: cut.append(d))
    row = ok(put(client, h.sito, role="member"))
    assert set(cut) == reached
    cut.clear()
    client.delete(f"{URL}/{row['id']}", headers=h.sito)
    assert set(cut) == reached
    cut.clear()
    ok(put(client, h.sito, user_id=h.joan_id))
    assert cut == ["joan"]


def test_a_change_of_who_it_reaches_meanwhile_is_a_conflict(client, h, db_engine, monkeypatch):
    real = ha_rules_routes.write_lock

    def lock(session):
        with Session(db_engine) as s:
            s.add(UserRecord(id="nueva", username="nueva", display_name="N", password_hash="x"))
            s.flush()
            s.add(MembershipRecord(user_id="nueva", home_id="home", role="member"))
            s.commit()
        real(session)

    monkeypatch.setattr(ha_rules_routes, "write_lock", lock)
    denied(put(client, h.sito, role="member"), "role_changed", 409)


def reach(client, headers, **who):
    r = client.get(f"{URL}/reach", params=who, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_reach_says_what_someone_can_touch(client, h, db_engine):
    h["house"].data["get_states"] += [_state("light.lampara", "on"), _state("switch.cafetera", "off")]
    h["house"].data["homeassistant/expose_entity/list"]["exposed_entities"] |= {
        "light.lampara": {"conversation": True}, "switch.cafetera": {"conversation": True}}
    h["house"].data["config/entity_registry/list"].append({"entity_id": "switch.cafetera", "id": "r1", "area_id": "cocina"})
    h["house"].run(_again(h["house"]))
    assert client.put("/home/ha/policies/switch.cafetera", json={"mode": "everyday"}, headers=h.sito).status_code == 200
    assert client.put("/home/ha/policies/lock.entrada", json={"mode": "blocked"}, headers=h.sito).status_code == 200
    # Lo mismo que ve ella en sus controles: un garaje se cierra sin ser admin; lo bloqueado y lo no expuesto, no.
    mine = client.get("/home/ha/controls", headers=h.joan).json()["entities"]
    can = sorted(e for e, rows in mine.items() if any(r["decision"] != "deny" for r in rows))
    everything = sorted(client.get("/home/ha/controls", headers=h.sito).json()["entities"])
    assert reach(client, h.sito, user_id=h.joan_id) == {
        "can": can, "cannot": [e for e in everything if e not in can], "restricted": False, "speaks": True}
    assert "light.taller" not in can and "lock.entrada" not in can and "switch.cafetera" in can
    # Prohibida la habitación menos una luz; y con una prohibición tampoco un enchufe.
    ok(put(client, h.sito, target="area", area_id="salon", user_id=h.joan_id))
    r = reach(client, h.sito, user_id=h.joan_id)
    assert "light.lampara" in r["cannot"] and "switch.cafetera" in r["cannot"] and "light.salon" in r["can"]
    assert (r["restricted"], r["speaks"]) == (True, False)
    ok(put(client, h.sito, "allow", target="entity", entity_id="light.lampara", user_id=h.joan_id))
    assert "light.lampara" in reach(client, h.sito, user_id=h.joan_id)["can"]


def test_reach_of_a_role(client, h):
    ok(put(client, h.sito, role="member"))
    r = reach(client, h.sito, role="member")
    assert "light.salon" in r["cannot"] and (r["restricted"], r["speaks"]) == (True, True)
    assert "light.salon" in reach(client, h.sito, role="admin")["can"]
    assert reach(client, h.sito, user_id=h.ids["sito"])["restricted"] is False
    assert "lock.entrada" in reach(client, h.sito, role="owner")["can"]
    chat = role(client, h.sito, "Solo hablar", "chat")
    assert reach(client, h.sito, role=chat)["can"] == []


def test_reach_shows_only_what_the_viewer_sees(client, h):
    rid = role(client, h.sito, "Encargado", "house.view", "house.control", "people", "roles")
    give(client, h, rid)
    r = reach(client, h.joan, role="member")
    assert "light.taller" not in r["can"] + r["cannot"] and "light.salon" in r["can"]
    assert "light.taller" in reach(client, h.sito, role="member")["cannot"]
    blind = role(client, h.sito, "Sin casa", "people", "roles")
    give(client, h, blind)
    assert client.get(f"{URL}/reach", params={"role": "member"}, headers=h.joan).status_code == 403


def test_reach_refuses_what_it_cannot_answer(client, h):
    for who in ({}, {"user_id": h.joan_id, "role": "member"}):
        r = client.get(f"{URL}/reach", params=who, headers=h.sito)
        assert (r.status_code, r.json()["detail"]["field"]) == (422, "subject")
    assert client.get(f"{URL}/reach", params={"user_id": "nadie"}, headers=h.sito).status_code == 404
    assert client.get(f"{URL}/reach", params={"role": "nadie"}, headers=h.sito).status_code == 404
    assert client.get(f"{URL}/reach", params={"role": "member"}, headers=h.tele).status_code == 403

    async def close():
        h["house"].home.tunnel_closed(h["house"].owner, "prueba")

    h["house"].run(close)
    r = client.get(f"{URL}/reach", params={"role": "member"}, headers=h.sito)
    assert (r.status_code, r.json()["detail"]["code"]) == (503, "ha_unavailable")


def test_there_is_a_limit(client, h, monkeypatch):
    monkeypatch.setattr(ha_rules_routes, "MAX_RULES", 1)
    ok(put(client, h.sito, user_id=h.joan_id))
    denied(put(client, h.sito, user_id=h.joan_id, domain="lock"), "too_many_rules", 409)


def test_a_device_without_a_person_keeps_the_rules_of_a_member(client, h, db_engine):
    with Session(db_engine) as s:
        assert s.get(ClientRecord, "tele").user_id is None
    ok(put(client, h.sito, target="all", role="member"))
    assert light(client, h.tele) == NO


def test_who_is_restricted_still_manages_what_is_theirs(client, h, db_engine):
    """Su rol da la casa y él ya no puede darla: eso no lo pone por debajo de sí mismo."""
    ok(put(client, h.sito, user_id=h.ids["admi"], domain="lock"))
    me = f"/home/users/{h.ids['admi']}"
    assert client.patch(me, json={"display_name": "Jefe"}, headers=h.jefe).status_code == 200
    assert client.patch("/home/devices/admi", json={"name": "Otro"}, headers=h.jefe).status_code == 200
    denied(client.patch(me, json={"role": "member"}, headers=h.jefe), "own_role")
    # A los demás que pueden con la casa, no: ni a otro con prohibiciones, que serán otras.
    ok(put(client, h.sito, user_id=h.joan_id))
    denied(client.patch(f"/home/users/{h.joan_id}", json={"display_name": "x"}, headers=h.jefe), "beyond_you")


def test_who_is_restricted_does_not_touch_the_agent_of_who_controls_the_house(client, h, db_engine, monkeypatch):
    """Ni darle uno, ni cambiar el suyo; y tampoco uno a sí mismo."""

    async def free(*_):
        return True

    monkeypatch.setattr(client.app.state.agent_setup, "check_new", free)
    jefe = h.ids["admi"]
    ok(put(client, h.sito, user_id=jefe))
    denied(client.post(f"/home/users/{h.joan_id}/agent", json={}, headers=h.jefe), "beyond_you")
    denied(client.post(f"/home/users/{jefe}/agent", json={}, headers=h.jefe), "own_agents")
    with Session(db_engine) as s:
        s.add(PersonalAgentRecord(agent_id="de-joan", user_id=h.joan_id, state="pending"))
        s.commit()
    denied(client.patch("/home/agents/de-joan", json={"tools": ["web"]}, headers=h.jefe), "beyond_you")
    denied(client.post("/home/agents/de-joan/retry", headers=h.jefe), "beyond_you")
    client.delete(f"{URL}/{client.get(URL, headers=h.sito).json()['rules'][0]['id']}", headers=h.sito)
    assert client.post("/home/agents/de-joan/retry", headers=h.jefe).status_code == 202  # sin la regla, sí
