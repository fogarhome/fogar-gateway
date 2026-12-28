"""Nadie toca a quien puede algo que él no puede (Entrega 2, paso 2): editar, dar una contraseña o rotar
una clave es ponerse en su lugar. Aquí, un admin limitado al agente `a` y lo que se le escapaba."""

import json

import pytest
from sqlmodel import Session, select

from fogar_gateway.api import home_routes
from fogar_gateway.db.models import (
    AuditEventRecord,
    ClientRecord,
    DeviceProfileRecord,
    MembershipRecord,
    ToolFamilyRecord,
    UserRecord,
)
from tests.integration.test_auth import _add_user
from tests.integration.test_person_agents import PW, _device, _limit_device, _limit_person, world  # noqa: F401


@pytest.fixture
def limited_admin(db_engine, world):  # noqa: F811
    """`admi` solo tiene `a`; Ana y la tele del salón, todos."""
    _limit_person(db_engine, world.ids["admi"], ["a"])
    return world


def _deny(r, detail):
    assert (r.status_code, r.json()["detail"]) == (403, detail), r.text


TOUCHES = {
    "editar a la persona": lambda c, w, h: c.patch(f"/home/users/{w.ids['ana']}", json={"display_name": "X"}, headers=h),
    "su contraseña": lambda c, w, h: c.put(f"/home/users/{w.ids['ana']}/password", json={"password": PW}, headers=h),
    "borrarla": lambda c, w, h: c.delete(f"/home/users/{w.ids['ana']}", headers=h),
    "la clave de su aparato": lambda c, w, h: c.post("/home/devices/ana/rotate-key", headers=h),
    "su aparato": lambda c, w, h: c.patch("/home/devices/ana", json={"name": "X"}, headers=h),
    "retirar su aparato": lambda c, w, h: c.delete("/home/devices/ana", headers=h),
    "la clave de la tele": lambda c, w, h: c.post("/home/devices/salon/rotate-key", headers=h),
    "la tele": lambda c, w, h: c.patch("/home/devices/salon", json={"name": "X"}, headers=h),
    "una herramienta de la tele": lambda c, w, h: c.put("/home/devices/salon/tools/x", json={"enabled": False}, headers=h),
    "sus reglas de la casa": lambda c, w, h: c.post(
        "/home/ha/rules", json={"user_id": w.ids["ana"], "target": "domain", "domain": "light", "effect": "deny"}, headers=h),
}
# La contraseña de Ana y la llave de su aparato solo las fija ella o la máquina (test_credentials_of_others.py).
HERS = {"su contraseña", "la clave de su aparato"}


@pytest.mark.parametrize("touch", TOUCHES)
def test_a_limited_admin_does_not_touch_who_has_more(client, db_engine, limited_admin, touch):
    w = limited_admin
    _deny(TOUCHES[touch](client, w, w.admi), "beyond_you")
    with Session(db_engine) as s:
        row = s.exec(select(AuditEventRecord).where(AuditEventRecord.reason == "beyond_you")).one()
    assert row.user_id == w.ids["admi"] and row.effect == "deny"


@pytest.mark.parametrize("touch", TOUCHES)
def test_nor_is_anyone_else_stopped(client, db_engine, limited_admin, admin_headers, touch):
    """Quien no puede más que el admin limitado, sí; y un dueño o la máquina, a cualquiera (lo suyo de
    Ana, solo la máquina)."""
    w = limited_admin
    r = TOUCHES[touch](client, w, w.sito)
    if touch in HERS:
        _deny(r, "others_credential")
    else:
        assert r.status_code < 300, r.text
    _limit_person(db_engine, w.ids["admi"], None)
    assert TOUCHES[touch](client, w, admin_headers).status_code in (200, 204, 404, 409)  # ya borrado / ya puesta


def test_a_limited_admin_manages_who_has_the_same_or_less(client, db_engine, limited_admin):
    w = limited_admin
    _limit_person(db_engine, w.ids["ana"], ["a"])
    _limit_device(db_engine, "salon", ["a"])
    for touch in ("editar a la persona", "la tele", "la clave de la tele"):
        assert TOUCHES[touch](client, w, w.admi).status_code < 300, touch
    for touch in HERS:
        _deny(TOUCHES[touch](client, w, w.admi), "others_credential")


@pytest.mark.parametrize("agents", [None, ["a", "main"]])
def test_a_new_device_or_code_carries_no_more_than_its_admin(client, db_engine, limited_admin, agents):
    body = {"name": "Nueva", "allowed_agents": agents}
    for path in ("/home/devices", "/home/pairing"):
        _deny(client.post(path, json=body, headers=limited_admin.admi), "agents_not_yours")
        assert client.post(path, json=body, headers=limited_admin.sito).status_code == 201
        r = client.post(path, json={"name": "Suya", "allowed_agents": ["a"]}, headers=limited_admin.admi)
        assert r.status_code == 201, r.text


def test_unsaid_a_new_device_or_code_gets_the_agents_of_its_admin(client, db_engine, limited_admin):
    """El panel no los pregunta: nace con los de quien lo crea, no con todos."""
    with Session(db_engine) as s:
        m = s.get(MembershipRecord, (limited_admin.ids["admi"], "home"))
        m.agent = "a"
        s.add(m)
        s.commit()
    r = client.post("/home/devices", json={"name": "Nueva"}, headers=limited_admin.admi)
    assert (r.json()["allowed_agents"], r.json()["default_agent"]) == (["a"], "a")
    r = client.post("/home/pairing", json={}, headers=limited_admin.admi)
    paired = client.post("/pair", json={"code": r.json()["code"]}).json()["client_id"]
    device = client.get(f"/home/devices/{paired}", headers=limited_admin.sito).json()
    assert (device["allowed_agents"], device["default_agent"]) == (["a"], "a")
    r = client.post("/home/devices", json={"name": "Otra"}, headers=limited_admin.sito)
    assert r.json()["allowed_agents"] is None


def test_a_device_is_not_widened_beyond_its_admin(client, db_engine, limited_admin):
    _limit_device(db_engine, "salon", ["a"])
    for agents in (None, ["a", "main"]):
        _deny(client.patch("/home/devices/salon", json={"allowed_agents": agents}, headers=limited_admin.admi),
              "agents_not_yours")
    assert client.patch("/home/devices/salon", json={"allowed_agents": []},
                        headers=limited_admin.admi).status_code == 200


def test_only_an_owner_removes_an_admin(client, db_engine, world):  # noqa: F811
    other = _add_user(db_engine, "otro", "admin")
    url = f"/home/users/{other}"
    _deny(client.patch(url, json={"role": "member"}, headers=world.admi), "owner_only")
    _deny(client.patch(url, json={"is_active": False}, headers=world.admi), "owner_only")
    _deny(client.delete(url, headers=world.admi), "owner_only")
    assert client.patch(url, json={"display_name": "Otro"}, headers=world.admi).status_code == 200
    # Hacer admin a un miembro sí puede (Sito, 2026-12-08), y un dueño quitarlo.
    assert client.patch(f"/home/users/{world.ids['ana']}", json={"role": "admin"}, headers=world.admi).status_code == 200
    assert client.patch(url, json={"role": "member"}, headers=world.sito).status_code == 200


def test_nobody_changes_their_own_role(client, db_engine, world, admin_headers):  # noqa: F811
    _add_user(db_engine, "socia", "owner")
    for who, headers in (("sito", world.sito), ("admi", world.admi)):
        r = client.patch(f"/home/users/{world.ids[who]}", json={"role": "member", "allowed_agents": None},
                         headers=headers)
        _deny(r, "own_role")
        # El mismo rol no es un cambio.
        same = {"role": "owner" if who == "sito" else "admin", "display_name": "Yo"}
        assert client.patch(f"/home/users/{world.ids[who]}", json=same, headers=headers).status_code == 200
    r = client.patch(f"/home/users/{world.ids['sito']}", json={"role": "member", "allowed_agents": None},
                     headers=admin_headers)
    assert r.status_code == 200  # la máquina, sí


def test_an_unreadable_list_is_not_more_than_anyone(client, db_engine, limited_admin):
    """Ilegible no concede nada: se puede reparar con lo que uno tiene."""
    _limit_person(db_engine, limited_admin.ids["ana"], "{")
    r = client.patch(f"/home/users/{limited_admin.ids['ana']}", json={"allowed_agents": ["a"], "agent": "a"},
                     headers=limited_admin.admi)
    assert r.status_code == 200 and json.loads(r.text)["allowed_agents"] == ["a"]


# --- lo que encontró la revisión ---


def test_a_restricted_device_of_someone_with_more_is_not_a_way_in(client, db_engine, limited_admin):
    """Su aparato solo tiene `a`, pero su clave lee las conversaciones privadas de Ana, que tiene todos."""
    _limit_device(db_engine, "ana", ["a"])
    for touch in ("la clave de su aparato", "su aparato", "retirar su aparato"):
        _deny(TOUCHES[touch](client, limited_admin, limited_admin.admi), "beyond_you")


def test_a_restricted_device_does_not_lift_its_own_limit(client, db_engine, world):  # noqa: F811
    _limit_device(db_engine, "admi", ["a"])
    _deny(client.patch("/home/devices/admi", json={"allowed_agents": None}, headers=world.admi), "beyond_you")


@pytest.mark.parametrize("touch", ["borrarla", "su aparato", "retirar su aparato", "la clave de la tele"])
def test_who_gains_power_meanwhile_is_not_touched(client, db_engine, limited_admin, monkeypatch, touch):
    """Entre decidir y escribir, Ana y la tele pasan a poder más: no se escribe nada."""
    w = limited_admin
    _limit_person(db_engine, w.ids["ana"], ["a"])
    _limit_device(db_engine, "salon", ["a"])
    real = home_routes.check

    def check(*args, **kwargs):
        decision = real(*args, **kwargs)
        _limit_person(db_engine, w.ids["ana"], None)
        _limit_device(db_engine, "salon", None)
        return decision

    monkeypatch.setattr(home_routes, "check", check)
    r = TOUCHES[touch](client, w, w.admi)
    assert r.status_code == 409 and r.json()["detail"] in ("user_changed", "device_changed"), r.text
    with Session(db_engine) as s:
        assert s.get(UserRecord, w.ids["ana"]) is not None
        assert s.get(ClientRecord, "ana").retired_at is None
    assert client.get("/conversations", headers=w.ana).status_code == 200  # su clave sigue valiendo


def test_a_code_does_not_replace_a_home_assistant_beyond_its_admin(client, db_engine, limited_admin):
    ha = {"client_type": "ha", "scopes": ["homeassistant:bridge"]}
    r = client.post("/home/devices", json={"name": "HA", **ha}, headers=limited_admin.sito)
    assert r.status_code == 201, r.text
    _deny(client.post("/home/pairing", json=ha, headers=limited_admin.admi), "beyond_you")
    assert client.post("/home/pairing", json=ha, headers=limited_admin.sito).status_code == 201
    _limit_device(db_engine, r.json()["id"], ["a"])
    assert client.post("/home/pairing", json=ha, headers=limited_admin.admi).status_code == 201


def test_reading_is_not_touching(client, limited_admin):
    assert client.get("/home/devices/salon/profiles", headers=limited_admin.admi).status_code == 200


def test_a_device_born_limited_has_an_agent_it_may_use(client, limited_admin):
    """El admin no tiene agente propio y el de lo común no está entre los suyos."""
    r = client.post("/home/devices", json={"name": "Nueva"}, headers=limited_admin.admi)
    assert (r.json()["allowed_agents"], r.json()["default_agent"]) == (["a"], "a")


# --- familias y perfiles (#612) ---


@pytest.fixture
def tools_home(db_engine, limited_admin):
    """La cocina y el patio solo tienen `a`; la sala, todos los agentes. Un perfil sin persona en la cocina."""
    for cid in ("cocina", "patio", "sala"):
        _device(db_engine, cid, ["conversations:write", "tools:provide"], None)
    for cid in ("cocina", "patio"):
        _limit_device(db_engine, cid, ["a"])
    _limit_person(db_engine, limited_admin.ids["ana"], ["a"])
    with Session(db_engine) as s:
        s.add(DeviceProfileRecord(client_id="cocina", profile_id="tv:uno", label="Uno"))
        s.commit()
    return limited_admin


def _family(db_engine, device_id):
    with Session(db_engine) as s:
        s.merge(ToolFamilyRecord(home_id="home", family="tv", client_id=device_id))
        s.commit()


def _stored(db_engine):
    with Session(db_engine) as s:
        family = s.get(ToolFamilyRecord, ("home", "tv"))
        profile = s.get(DeviceProfileRecord, ("cocina", "tv:uno"))
        return family and family.client_id, profile and profile.user_id


def _give(client, device_id, h):
    return client.put("/home/tools/families/tv", json={"device_id": device_id}, headers=h)


def _link(client, user_id, h):
    return client.put("/home/devices/cocina/profiles/tv:uno", json={"user_id": user_id}, headers=h)


@pytest.mark.parametrize(("before", "after"), [(None, "sala"), ("sala", "cocina"), ("sala", None)])
def test_a_family_is_not_moved_to_or_from_a_device_with_more(client, db_engine, tools_home, before, after):
    if before:
        _family(db_engine, before)
    _deny(_give(client, after, tools_home.admi), "beyond_you")
    assert _stored(db_engine)[0] == before
    with Session(db_engine) as s:
        row = s.exec(select(AuditEventRecord).where(AuditEventRecord.reason == "beyond_you")).one()
    assert (row.action, row.resource_type, row.resource_id) == ("tools.families.assign", "device", "sala")
    assert _give(client, after, tools_home.sito).status_code == 200  # el dueño, sí


def test_a_family_moves_between_devices_within_reach(client, db_engine, tools_home):
    for device_id in ("cocina", "patio", None):
        assert _give(client, device_id, tools_home.admi).status_code == 200
        assert _stored(db_engine)[0] == device_id


def test_a_profile_is_not_linked_to_or_taken_from_someone_with_more(client, db_engine, tools_home):
    w = tools_home
    ana, link = w.ids["ana"], "/home/devices/cocina/profiles/tv:uno"
    _deny(_link(client, w.ids["sito"], w.admi), "beyond_you")
    assert _link(client, ana, w.admi).status_code == 204  # Ana solo tiene `a`
    _limit_person(db_engine, ana, None)
    for r in (_link(client, None, w.admi), _link(client, w.ids["admi"], w.admi), client.delete(link, headers=w.admi)):
        _deny(r, "owner_only")  # el perfil ya es de Ana: quitárselo es de un dueño
    assert _stored(db_engine)[1] == ana
    with Session(db_engine) as s:
        rows = s.exec(select(AuditEventRecord).where(AuditEventRecord.reason == "beyond_you")).all()
    assert {(r.resource_type, r.resource_id) for r in rows} == {("person", w.ids["sito"])}
    assert _link(client, w.ids["sito"], w.sito).status_code == 204
    assert client.delete(link, headers=w.sito).status_code == 204


@pytest.mark.parametrize("what", ["familia", "enlazar", "borrar"])
def test_families_and_profiles_notice_a_change_after_deciding(client, db_engine, tools_home, monkeypatch, what):
    w, ana = tools_home, tools_home.ids["ana"]
    _family(db_engine, "cocina")
    if what == "borrar":
        assert _link(client, ana, w.admi).status_code == 204
    real = home_routes.check

    def check(*args, **kwargs):
        decision = real(*args, **kwargs)
        if what == "familia" or args[2].type == "person":  # la última decisión antes de escribir
            _limit_person(db_engine, ana, None)
            _family(db_engine, "sala")
        return decision

    before = _stored(db_engine)[1]
    monkeypatch.setattr(home_routes, "check", check)
    r = {
        "familia": lambda: _give(client, "patio", w.admi),
        "enlazar": lambda: _link(client, ana, w.admi),
        "borrar": lambda: client.delete("/home/devices/cocina/profiles/tv:uno", headers=w.sito),  # el de Ana: un dueño
    }[what]()
    assert (r.status_code, r.json()["detail"]) == (409, "device_changed" if what == "familia" else "user_changed")
    assert _stored(db_engine) == ("sala", before)


def test_a_device_shows_what_it_may_do_today_and_keeps_what_it_asked_for(client, db_engine, world, monkeypatch):  # noqa: F811
    """#614: `scopes` es lo guardado; `effective_scopes`, lo que deja hoy el rol de su persona."""
    published = []
    monkeypatch.setattr(home_routes.device_feed, "publish", lambda app, data, personal: published.append(data))
    with Session(db_engine) as s:  # Ana es miembro, y su aparato pidió administrar
        s.get_one(ClientRecord, "ana").scopes = json.dumps(["conversations:write", "home:admin"])
        s.commit()

    def ana():
        listed = {d["id"]: d for d in client.get("/home/devices", headers=world.sito).json()}["ana"]
        one = client.get("/home/devices/ana", headers=world.sito).json()
        assert one["effective_scopes"] == listed["effective_scopes"]
        return one

    device = ana()
    assert "home:admin" in device["scopes"]
    assert device["effective_scopes"] == ["conversations:read", "conversations:write", "home:control"]
    r = client.patch("/home/devices/ana", json={"name": "Móvil"}, headers=world.sito)
    assert r.json()["scopes"] == device["scopes"] and r.json()["effective_scopes"] == device["effective_scopes"]
    assert published[-1]["device"]["effective_scopes"] == device["effective_scopes"]
    assert client.patch(f"/home/users/{world.ids['ana']}", json={"role": "admin"}, headers=world.sito).status_code == 200
    assert "home:admin" in ana()["effective_scopes"]
    salon = client.get("/home/devices/salon", headers=world.sito).json()
    assert salon["user_id"] is None and "conversations:write" in salon["effective_scopes"]
