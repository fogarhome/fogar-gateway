"""La copia de HA del panel no da lo personal (personas, rastreadores, zonas, app del móvil) a nadie
que no sea la máquina: ni a un admin con `home:admin` ni a un miembro aunque esté expuesto a Assist.
Es la misma regla que ya aplican las herramientas del agente (`model.is_personal`). Datos ficticios."""

import asyncio
import json

import pytest
from sqlmodel import Session

from fogar_gateway.db.models import ClientRecord, MembershipRecord, UserRecord
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.ha.home import HomeAssistantHome
from tests.fakes.fake_ha import T0, FakeHa
from tests.integration.conftest import ADMIN_TOKEN

HOME = ["conversations:read", "conversations:write", "home:read", "home:control"]
ADMIN = [*HOME, "home:admin"]
PERSONAL = {
    "person.ana",
    "device_tracker.telefono_ana",
    "sensor.telefono_ana_geocoded_location",
    "zone.home",
}


def _person(db_engine, username: str, role: str) -> str:
    with Session(db_engine) as s:
        user = UserRecord(username=username, display_name=username.title(), password_hash="x")
        s.add(user)
        s.commit()
        s.add(MembershipRecord(user_id=user.id, home_id="home", role=role))
        s.commit()
        return user.id


def _device(db_engine, cid: str, scopes: list[str], user_id: str) -> dict:
    with Session(db_engine) as s:
        s.add(ClientRecord(id=cid, name=cid, key_hash=hash_key(f"llave-falsa-{cid}"),
                           user_id=user_id, scopes=json.dumps(scopes)))
        s.commit()
    return {"authorization": f"Bearer llave-falsa-{cid}"}


def _ent(entity_id: str, platform: str | None, device_id: str | None = None) -> dict:
    return {"entity_id": entity_id, "platform": platform, "name": entity_id, "original_name": None,
            "device_id": device_id, "area_id": None, "labels": [], "hidden_by": None,
            "disabled_by": None, "entity_category": None}


def _st(entity_id: str, state: str) -> dict:
    return {"entity_id": entity_id, "state": state, "attributes": {}, "last_changed": T0,
            "last_updated": T0}


async def _until(cond, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        if loop.time() > end:
            raise AssertionError("la copia de HA no llegó a ready")
        await asyncio.sleep(0.001)


def _with_personal(fake: FakeHa) -> None:
    d = fake.data
    d["config/device_registry/list"] = [
        *d["config/device_registry/list"],
        {"id": "movil", "name": "Móvil de Ana", "name_by_user": None, "area_id": None,
         "manufacturer": "Fabricante", "model": "Modelo"},
    ]
    d["config/entity_registry/list"] += [
        _ent("person.ana", "person"),
        _ent("zone.home", None),
        _ent("device_tracker.telefono_ana", "mobile_app", "movil"),
        _ent("sensor.telefono_ana_geocoded_location", "mobile_app", "movil"),
    ]
    d["get_states"] += [
        _st("person.ana", "Trabajo"),
        _st("zone.home", "2"),
        _st("device_tracker.telefono_ana", "not_home"),
        _st("sensor.telefono_ana_geocoded_location", "Calle Inventada 7, 00000 Ninguna"),
    ]
    # La persona y la zona están expuestas a Assist (para «¿está Ana en casa?»).
    exposed = d["homeassistant/expose_entity/list"]["exposed_entities"]
    exposed["person.ana"] = {"conversation": True}
    exposed["zone.home"] = {"conversation": True}


@pytest.fixture
def casa(client, db_engine):
    from fogar_gateway.main import app

    heads = {
        "pablo": _device(db_engine, "movil-pablo", ADMIN, _person(db_engine, "pablo", "admin")),
        "luis": _device(db_engine, "movil-luis", HOME, _person(db_engine, "luis", "member")),
        "machine": {"X-Admin-Token": ADMIN_TOKEN},
    }
    home = app.state.ha_home

    async def go():
        fake = FakeHa(home)
        _with_personal(fake)
        fake.open()
        await _until(lambda: home.status == "ready")

    client.portal.call(go)
    return heads


def _seen(client, headers) -> dict:
    r = client.get("/home/ha/home", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_admin_does_not_get_where_another_person_is(client, casa):
    snap = _seen(client, casa["pablo"])
    seen = {e["entity_id"]: e["state"] for e in snap["entities"] if e["entity_id"] in PERSONAL}
    assert seen == {}, f"el admin recibe lo personal: {seen}"
    assert "light.lampara" in {e["entity_id"] for e in snap["entities"]}
    # El móvil de Ana, cuyas entidades son todas personales, tampoco se ve.
    assert "movil" not in {d["id"] for d in snap["devices"]}


def test_member_does_not_get_a_person_even_if_exposed(client, casa):
    snap = _seen(client, casa["luis"])
    seen = {e["entity_id"]: e["state"] for e in snap["entities"] if e["entity_id"] in PERSONAL}
    assert seen == {}, f"un miembro recibe lo personal: {seen}"


def test_machine_still_sees_the_whole_copy(client, casa):
    snap = _seen(client, casa["machine"])
    assert {e["entity_id"] for e in snap["entities"]} >= PERSONAL
    assert "movil" in {d["id"] for d in snap["devices"]}


# Las rutas de mando (`/controls`, `/policies`, actuar) siguen la misma regla: una entidad personal
# que además se puede mandar (la linterna del móvil de Ana) no existe para quien no es la máquina.

LINTERNA = "light.telefono_ana_linterna"
INTERRUPTOR = "switch.telefono_ana_wifi"


@pytest.fixture
def casa_mando(client, db_engine):
    from fogar_gateway.main import app

    heads = {
        "pablo": _device(db_engine, "movil-pablo", ADMIN, _person(db_engine, "pablo", "admin")),
        "luis": _device(db_engine, "movil-luis", HOME, _person(db_engine, "luis", "member")),
        "machine": {"X-Admin-Token": ADMIN_TOKEN},
    }
    home = app.state.ha_home

    async def go():
        fake = FakeHa(home)
        _with_personal(fake)
        d = fake.data
        for entity_id, state in ((LINTERNA, "on"), (INTERRUPTOR, "on")):
            d["config/entity_registry/list"].append(
                {**_ent(entity_id, "mobile_app", "movil"), "id": f"reg-{entity_id}"})
            d["get_states"].append(_st(entity_id, state))
            d["homeassistant/expose_entity/list"]["exposed_entities"][entity_id] = {"conversation": True}
        fake.open()
        await _until(lambda: home.status == "ready")

    client.portal.call(go)
    return heads


def _controls(client, headers) -> set[str]:
    r = client.get("/home/ha/controls", headers=headers)
    assert r.status_code == 200, r.text
    return set(r.json()["entities"])


def test_control_routes_hide_personal_entities_unless_machine(client, casa_mando):
    for who in ("pablo", "luis"):
        assert not {LINTERNA, INTERRUPTOR} & _controls(client, casa_mando[who]), who
        r = client.post(f"/home/ha/entities/{LINTERNA}/actions", json={"action": "turn_off"},
                        headers=casa_mando[who])
        assert (r.status_code, r.json()["detail"]["code"]) == (404, "entity_not_found"), (who, r.text)
    policies = client.get("/home/ha/policies", headers=casa_mando["pablo"]).json()
    assert INTERRUPTOR not in policies["classifiable"] + policies["unclassified"]
    r = client.put(f"/home/ha/policies/{INTERRUPTOR}", json={"mode": "blocked"}, headers=casa_mando["pablo"])
    assert (r.status_code, r.json()["detail"]["code"]) == (404, "entity_not_found"), r.text
    # La máquina sí: las ve y les pone un ajuste.
    assert {LINTERNA, INTERRUPTOR} <= _controls(client, casa_mando["machine"])
    policies = client.get("/home/ha/policies", headers=casa_mando["machine"]).json()
    assert INTERRUPTOR in policies["classifiable"]
    r = client.put(f"/home/ha/policies/{INTERRUPTOR}", json={"mode": "blocked"}, headers=casa_mando["machine"])
    assert r.status_code == 200, r.text
    assert INTERRUPTOR not in {p["entity_id"] for p in client.get(
        "/home/ha/policies", headers=casa_mando["pablo"]).json()["policies"]}


# El stream: los eventos `state` y los `snapshot` siguen la misma regla.


@pytest.fixture
async def home():
    h = HomeAssistantHome()
    yield h
    await h.aclose()


def _drain(listener) -> list[dict]:
    out = []
    while not listener.queue.empty():
        out.append(listener.queue.get_nowait()[1])  # (id, evento)
    return out


async def test_stream_events_skip_personal_entities_unless_machine(home):
    fake = FakeHa(home)
    _with_personal(fake)
    fake.open()
    await _until(lambda: home.status == "ready")
    admin = home.listen()
    limited = home.listen(exposed_only=True)
    machine = home.listen(personal=True)
    state = {"state": "Casa", "attributes": {}, "last_changed": T0, "last_updated": T0}
    fake.emit_state("person.ana", state)
    fake.emit_state("sensor.telefono_ana_geocoded_location", {**state, "state": "Otra calle 1"})
    assert _drain(admin) == [] and _drain(limited) == []
    assert [e["entity_id"] for e in _drain(machine)] == [
        "person.ana", "sensor.telefono_ana_geocoded_location",
    ]
    home._emit_snapshot()
    for listener in (admin, limited):
        [snap] = _drain(listener)
        assert not PERSONAL & {e["entity_id"] for e in snap["entities"]}
        assert "movil" not in {d["id"] for d in snap["devices"]}
    [snap] = _drain(machine)
    assert {e["entity_id"] for e in snap["entities"]} >= PERSONAL


async def test_new_entity_waits_for_its_registry_entry(home, monkeypatch):
    """HA da de alta un sensor del móvil (aviso del registro) y escribe su estado antes de que el
    gateway relea el registro: sin su entrada, la entidad aún no se sabe si es personal, así que no
    sale para nadie hasta la relectura; después, solo para la máquina."""
    from fogar_gateway.services.ha import home as home_mod

    monkeypatch.setattr(home_mod, "REGISTRY_DEBOUNCE_S", 0.05)
    fake = FakeHa(home)
    _with_personal(fake)
    fake.open()
    await _until(lambda: home.status == "ready")
    admin, machine = home.listen(), home.listen(personal=True)
    new = "sensor.telefono_ana_wifi_connection"
    fake.data["config/entity_registry/list"].append(_ent(new, "mobile_app", "movil"))
    fake.emit_registry_updated("entity")
    fake.emit_state(new, {"state": "WiFi-Inventada", "attributes": {}, "last_changed": T0,
                          "last_updated": T0})
    await asyncio.sleep(0)
    assert new not in {e["entity_id"] for e in home.snapshot()["entities"]}
    assert not [e for e in _drain(admin) if e.get("entity_id") == new]
    await _until(lambda: new in {e["entity_id"] for e in home.snapshot(personal=True)["entities"]})
    assert new not in {e["entity_id"] for e in home.snapshot()["entities"]}
    for event in _drain(admin):
        assert new not in {e["entity_id"] for e in event.get("entities", [])}
        assert event.get("entity_id") != new
    assert any(new in {e["entity_id"] for e in ev.get("entities", [])} for ev in _drain(machine))


async def test_new_entity_during_a_running_refetch_waits_too(home, monkeypatch):
    """La misma carrera con una relectura ya en marcha (la lista del registro ya leída): la foto con
    la que termina esa relectura tampoco lleva la entidad nueva."""
    from fogar_gateway.services.ha import home as home_mod

    monkeypatch.setattr(home_mod, "REGISTRY_DEBOUNCE_S", 0.01)
    fake = FakeHa(home)
    _with_personal(fake)
    fake.open()
    await _until(lambda: home.status == "ready")
    admin = home.listen()
    fake.hold("config/entity_registry/get_entries")
    before = fake.requests["config/entity_registry/get_entries"]
    fake.emit_registry_updated("entity")
    await _until(lambda: fake.requests["config/entity_registry/get_entries"] > before)
    new = "sensor.telefono_ana_geocoded_location_2"
    fake.data["config/entity_registry/list"].append(_ent(new, "mobile_app", "movil"))
    fake.emit_registry_updated("entity")
    fake.emit_state(new, {"state": "Calle Falsa 1", "attributes": {}, "last_changed": T0,
                          "last_updated": T0})
    fake.release("config/entity_registry/get_entries")
    await _until(lambda: new in {e["entity_id"] for e in home.snapshot(personal=True)["entities"]})
    for event in _drain(admin):
        assert new not in {e["entity_id"] for e in event.get("entities", [])}
        assert event.get("entity_id") != new
    assert new not in {e["entity_id"] for e in home.snapshot()["entities"]}


@pytest.mark.parametrize("kind", ["admin", "limited", "machine"])
async def test_the_sse_route_follows_the_rule_also_for_removed(home, monkeypatch, kind):
    """Por la ruta del stream: foto, eventos `state` y la baja (`removed`) de una entidad personal."""
    import json as _json
    from types import SimpleNamespace

    from fogar_gateway.api import ha_home_routes
    from fogar_gateway.api.deps import Machine

    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 0.6)
    monkeypatch.setattr(ha_home_routes, "actor_kind", lambda _p: kind)
    fake = FakeHa(home)
    _with_personal(fake)
    fake.open()
    await _until(lambda: home.status == "ready")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(ha_home=home)))
    body = (await ha_home_routes.get_stream(request, Machine(), None)).body_iterator
    chunks = [await anext(body) for _ in range(3)]
    state = {"state": "Casa", "attributes": {}, "last_changed": T0, "last_updated": T0}
    fake.emit_state("person.ana", state)
    fake.emit_state("device_tracker.telefono_ana", None)  # baja

    async def rest():
        return [c async for c in body]

    chunks += await asyncio.wait_for(rest(), 3)
    events = [_json.loads(line[6:]) for c in chunks for line in c.splitlines()
              if line.startswith("data: ")]
    seen = set().union(*({e["entity_id"] for e in x.get("entities", [])} | {x.get("entity_id")}
                         for x in events))
    if kind == "machine":
        assert seen >= PERSONAL
    else:
        assert not PERSONAL & seen


@pytest.mark.parametrize("exposed_only", [False, True])
async def test_resuming_never_hands_back_what_is_personal(home, exposed_only):
    """Reanudar con `Last-Event-ID` (`replay`) sigue la misma regla que en vivo: lo personal, solo la
    máquina, también si estaba expuesto a Assist."""
    fake = FakeHa(home)
    _with_personal(fake)
    fake.open()
    await _until(lambda: home.status == "ready")
    before = home.last_id
    state = {"state": "trabajo", "attributes": {}, "last_changed": T0, "last_updated": T0}
    fake.emit_state("person.ana", state)
    fake.emit_state("device_tracker.telefono_ana", None)  # baja
    await _until(lambda: home.last_id >= before + 2)
    someone = home.listen(exposed_only, "aparato")
    machine = home.listen(False, None, personal=True)
    try:
        got = home.replay(someone, before)
        assert got is not None and not PERSONAL & {e.get("entity_id") for _, e in got}
        assert PERSONAL & {e.get("entity_id") for _, e in home.replay(machine, before) or []}
    finally:
        someone.close()
        machine.close()


@pytest.fixture
def casa_reglas(client, db_engine):
    """Como `casa`, con un mando que viene del móvil de Ana (personal y con acciones)."""
    from fogar_gateway.main import app

    luis = _person(db_engine, "luis", "member")
    heads = {
        "pablo": _device(db_engine, "movil-pablo", ADMIN, _person(db_engine, "pablo", "admin")),
        "machine": {"X-Admin-Token": ADMIN_TOKEN},
        "luis_id": luis,
    }
    home = app.state.ha_home

    async def go():
        fake = FakeHa(home)
        _with_personal(fake)
        fake.data["config/entity_registry/list"].append(
            _ent("switch.telefono_ana_linterna", "mobile_app", "movil"))
        fake.data["get_states"].append(_st("switch.telefono_ana_linterna", "off"))
        fake.open()
        await _until(lambda: home.status == "ready")

    client.portal.call(go)
    return heads


def test_house_rules_do_not_show_what_is_personal(client, casa_reglas):
    """#648: «qué puede tocar» y crear una regla tratan lo personal como inexistente salvo para la máquina."""
    mando = "switch.telefono_ana_linterna"
    url = f"/home/ha/rules/reach?user_id={casa_reglas['luis_id']}"
    r = client.get(url, headers=casa_reglas["pablo"])
    assert r.status_code == 200, r.text
    assert mando not in {*r.json()["can"], *r.json()["cannot"]}
    r = client.get(url, headers=casa_reglas["machine"])
    assert mando in {*r.json()["can"], *r.json()["cannot"]}
    body = {"user_id": casa_reglas["luis_id"], "target": "entity", "effect": "deny"}
    r = client.post("/home/ha/rules", json={**body, "entity_id": mando}, headers=casa_reglas["pablo"])
    nobody = client.post("/home/ha/rules", json={**body, "entity_id": "switch.no_existe"},
                         headers=casa_reglas["pablo"])
    assert (r.status_code, r.json()) == (nobody.status_code, nobody.json())
    r = client.post("/home/ha/rules", json={**body, "entity_id": mando}, headers=casa_reglas["machine"])
    assert r.status_code == 201, r.text
    rule = r.json()["id"]
    # La que puso la máquina tampoco se ve ni se quita desde otro sitio.
    assert rule not in {x["id"] for x in client.get("/home/ha/rules", headers=casa_reglas["pablo"]).json()["rules"]}
    assert rule in {x["id"] for x in client.get("/home/ha/rules", headers=casa_reglas["machine"]).json()["rules"]}
    r = client.delete(f"/home/ha/rules/{rule}", headers=casa_reglas["pablo"])
    nobody = client.delete("/home/ha/rules/no-existe", headers=casa_reglas["pablo"])
    assert (r.status_code, r.json()) == (nobody.status_code, nobody.json()) == (404, nobody.json())
    assert client.delete(f"/home/ha/rules/{rule}", headers=casa_reglas["machine"]).status_code == 204


def test_a_rule_on_something_personal_stays_hidden_after_a_rename(client, db_engine, casa_mando):
    """La regla guarda el `entity_id` de cuando se puso y el `registry_id`: si HA renombra la entidad,
    tampoco se ve ni se quita desde otro sitio que la máquina."""
    from fogar_gateway.db.models import HaRuleRecord

    users = client.get("/home/users", headers=casa_mando["machine"]).json()
    luis = next(u["id"] for u in users if u["username"] == "luis")
    with Session(db_engine) as s:
        row = HaRuleRecord(user_id=luis, target="entity", entity_id="light.nombre_de_antes",
                           registry_id=f"reg-{LINTERNA}", effect="deny")
        s.add(row)
        s.commit()
        rule = row.id
    assert rule not in {r["id"] for r in client.get("/home/ha/rules", headers=casa_mando["pablo"]).json()["rules"]}
    assert client.delete(f"/home/ha/rules/{rule}", headers=casa_mando["pablo"]).status_code == 404
    assert rule in {r["id"] for r in client.get("/home/ha/rules", headers=casa_mando["machine"]).json()["rules"]}


def test_only_the_machine_puts_a_rule_on_a_personal_device(client, casa_reglas):
    body = {"user_id": casa_reglas["luis_id"], "target": "device", "effect": "deny"}
    r = client.post("/home/ha/rules", json={**body, "device_id": "movil"}, headers=casa_reglas["pablo"])
    nobody = client.post("/home/ha/rules", json={**body, "device_id": "no-existe"}, headers=casa_reglas["pablo"])
    assert (r.status_code, r.json()) == (nobody.status_code, nobody.json())
    r = client.post("/home/ha/rules", json={**body, "device_id": "movil"}, headers=casa_reglas["machine"])
    assert r.status_code == 201, r.text
