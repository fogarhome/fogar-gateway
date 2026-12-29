"""`/home/ha/stream` con lo que cada uno puede ver: al conectar, en los cambios y al reanudar, y que un
cambio de rol, de permisos o de reglas de la casa con el stream abierto lo corta al momento (el stream
dura 600 s y reanuda sin foto: ya no hay una reapertura cada 25 s que lo arregle) y al volver recibe la
foto y los controles de ahora."""

import json
import threading
import time

import pytest
from sqlmodel import Session

from fogar_gateway.api import ha_home_routes
from fogar_gateway.db.models import HaRuleRecord, MembershipRecord
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.ha import home as home_mod
from tests.integration.test_ha_control_api import _state
from tests.integration.test_ha_control_api import house as house
from tests.integration.test_ha_control_api import ready as ready
from tests.integration.test_ha_home_api import _until
from tests.integration.test_ha_rules_api import h as h
from tests.integration.test_ha_rules_api import ok, put
from tests.integration.test_person_agents import world as world
from tests.integration.test_roles import give, role
from tests.integration.test_roles import w as w

MACHINE = {"x-admin-token": "test-admin-token"}
EXPOSED = {"light.salon", "lock.entrada", "cover.garaje"}  # lo expuesto a Assist en la casa de prueba
KIDS = ("house.view", "house.control", "chat")  # un rol propio como el de Miembro


def _sse(text: str) -> list[tuple[int | None, dict]]:
    out = []
    for block in text.split("\n\n"):
        event_id, data = None, None
        for line in block.splitlines():
            if line.startswith("id: "):
                event_id = int(line[4:])
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if data is not None:
            out.append((event_id, data))
    return out


def _read(client, headers, last_id: int | None = None) -> list[tuple[int | None, dict]]:
    resume = {} if last_id is None else {"last-event-id": str(last_id)}
    r = client.get("/home/ha/stream", headers={**headers, **resume})
    assert r.status_code == 200, r.text
    return _sse(r.text)


def _types(events) -> list[str]:
    return [e["type"] for _, e in events]


def _seen(events) -> set[str]:
    (snap,) = [e for _, e in events if e["type"] == "snapshot"]
    return {e["entity_id"] for e in snap["entities"]}


def _controls(client, headers, entity_id: str = "light.salon") -> set[tuple[str, str | None]] | None:
    rows = client.get("/home/ha/controls", headers=headers).json()["entities"].get(entity_id)
    return None if rows is None else {(c["decision"], c["reason"]) for c in rows}


@pytest.fixture
def opened(monkeypatch):
    """Se enciende cuando un stream pasó `_same_view`: abierto con lo que se decidió al autenticar."""
    event = threading.Event()
    real = ha_home_routes._same_view

    async def watched(*args):
        same = await real(*args)
        event.set()
        return same

    monkeypatch.setattr(ha_home_routes, "_same_view", watched)
    return event


def _while_open(client, headers, opened, change, monkeypatch, *, cut: bool = True) -> list:
    """Abre el stream, hace `change` con él abierto y devuelve lo recibido. Con `cut`, el stream tiene
    que acabar al momento (sin corte duraría `HA_STREAM_MAX_S`)."""
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 8.0 if cut else 2.0)
    got: dict = {}
    thread = threading.Thread(target=lambda: got.update(events=_read(client, headers)))
    opened.clear()
    thread.start()
    assert opened.wait(3), "the stream never opened"
    change()
    changed_at = time.monotonic()
    thread.join(timeout=4)
    assert not thread.is_alive(), "the stream is still open after the change"
    if cut:
        assert time.monotonic() - changed_at < 2
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 0.05)  # lo que sigue solo lee la cabeza
    return got["events"]


def _emit(fake, entity_id: str, value: str, minute: int) -> None:
    """Otro estado, con los atributos de la casa de prueba: un nombre que cambia traería además una foto."""
    (attributes,) = [e["attributes"] for e in fake.data["get_states"] if e["entity_id"] == entity_id]

    async def go():
        at = f"2026-11-30T12:{minute:02d}:00+00:00"
        fake.emit_state(entity_id, {**_state(entity_id, value, attributes), "last_updated": at})
        await _until(lambda: fake.home.entity(entity_id)["state"] == value)

    fake.run(go)


# --- Al conectar, en los cambios y al reanudar ---


def test_on_connect_each_one_gets_their_part_of_the_house(client, h, monkeypatch):
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 0.05)
    every = {e["entity_id"] for e in client.get("/home/ha/home", headers=MACHINE).json()["entities"]}
    assert "light.taller" in every and every > EXPOSED
    for name, view in (("joan", EXPOSED), ("tele", EXPOSED), ("jefe", every), ("duena", every)):
        events = _read(client, h[name])
        assert _types(events) == ["status", "snapshot"], name
        assert events[0][1]["status"] == "ready" and events[0][0] is None
        assert _seen(events) == view, name
        # Lo de sus controles es lo de su foto: nada que no vea.
        assert set(client.get("/home/ha/controls", headers=h[name]).json()["entities"]) <= view, name


def test_a_change_of_what_they_cannot_see_never_reaches_them(client, h, opened, monkeypatch):
    def change():
        _emit(h.house, "light.taller", "on", 1)  # no expuesta
        _emit(h.house, "light.salon", "on", 2)

    events = _while_open(client, h.joan, opened, change, monkeypatch, cut=False)
    assert _types(events) == ["status", "snapshot", "state"]
    assert events[2][1]["entity_id"] == "light.salon"
    assert "light.taller" not in json.dumps(events)
    snap_id = events[1][0]
    # Al reanudar, igual: a cada uno solo lo suyo de lo que se perdió.
    _emit(h.house, "light.taller", "off", 3)
    _emit(h.house, "light.salon", "off", 4)
    limited = _read(client, h.joan, events[-1][0])
    assert [(e["type"], e.get("entity_id")) for _, e in limited] == [("status", None), ("state", "light.salon")]
    whole = _read(client, h.jefe, snap_id)
    assert [e.get("entity_id") for _, e in whole] == [None, "light.taller", "light.salon", "light.taller", "light.salon"]


# --- Con el stream abierto, le cambian lo que ve o lo que toca ---


def _admin_to_member(client, h):
    r = client.patch(f"/home/users/{h.ids['admi']}", json={"role": "member"}, headers=h.sito)
    assert r.status_code == 200, r.text


def _kids_with_a_rule(client, h):
    h["rid"] = role(client, h.sito, "Niños", *KIDS)
    ok(put(client, h.sito, role=h.rid))


def _kids(client, h):
    h["rid"] = role(client, h.sito, "Niños", *KIDS)
    give(client, h, h.rid)


def _kids_lose_the_house(client, h):
    r = client.patch(f"/home/roles/{h.rid}", json={"permissions": ["house.view", "chat"]}, headers=h.sito)
    assert r.status_code == 200, r.text


def _tele_only_sees(client, h):
    r = client.patch("/home/devices/tele", json={"scopes": ["conversations:write", "home:read"]}, headers=h.sito)
    assert r.status_code == 200, r.text


def _rule_for_joan(client, h):
    h["rule"] = ok(put(client, h.sito, user_id=h.joan_id))["id"]


def _rule_gone(client, h):
    assert client.delete(f"/home/ha/rules/{h.rule}", headers=h.sito).status_code == 204


NO = {("deny", "house_rule")}
YES = {("allow", None)}
ALL = "all"  # toda la casa, como la ve la máquina

# (aparato, antes de abrir, el cambio, lo que ve después, sus controles de `light.salon` después)
CHANGES = {
    "admin pasa a miembro": ("jefe", None, _admin_to_member, EXPOSED, YES),
    "miembro pasa a un rol propio con una regla": ("joan", _kids_with_a_rule, lambda c, h: give(c, h, h.rid), EXPOSED, NO),
    "su rol propio pierde la casa": ("joan", _kids, _kids_lose_the_house, EXPOSED, None),
    "el aparato pierde home:control": ("tele", None, _tele_only_sees, EXPOSED, {("deny", "missing_scope")}),
    "una regla para él": ("joan", None, _rule_for_joan, EXPOSED, NO),
    "se quita su regla": ("joan", _rule_for_joan, _rule_gone, EXPOSED, YES),
    "una regla del rol Miembro, a un aparato del hogar": ("tele", None, lambda c, h: ok(put(c, h.sito, role="member")), EXPOSED, NO),
    "una regla de su rol propio": ("joan", _kids, lambda c, h: ok(put(c, h.sito, role=h.rid)), EXPOSED, NO),
    "una regla del rol Administrador": ("jefe", None, lambda c, h: ok(put(c, h.sito, role="admin")), ALL, NO),
}


@pytest.mark.parametrize("case", CHANGES)
def test_a_change_with_the_stream_open_cuts_it_and_the_reconnect_sees_what_is_now(
    client, h, opened, monkeypatch, case
):
    device, before, change, view, controls = CHANGES[case]
    if before is not None:
        before(client, h)
    events = _while_open(client, h[device], opened, lambda: change(client, h), monkeypatch)
    assert _types(events) == ["status", "snapshot"]
    # Aunque nada cambió en la casa, al volver no se reanuda: foto entera, con lo que ve ahora.
    again = _read(client, h[device], events[-1][0])
    assert _types(again) == ["status", "snapshot"]
    every = {e["entity_id"] for e in client.get("/home/ha/home", headers=MACHINE).json()["entities"]}
    assert _seen(again) == (every if view == ALL else view)
    now = _controls(client, h[device])
    if controls is None:  # sin el permiso de la casa, nada se toca
        assert now is not None and {d for d, _ in now} == {"deny"}
    else:
        assert now == controls
    assert "light.taller" not in client.get("/home/ha/controls", headers=h[device]).json()["entities"] or view == ALL


def test_moving_an_entity_to_another_room_changes_its_controls_and_comes_as_a_snapshot(
    client, h, opened, monkeypatch
):
    """Una regla por habitación depende de dónde pone HA la entidad: moverla cambia `/controls` sin que
    llegue ningún `controls`, solo una foto con el `area_id` nuevo. Con el stream de 600 s que reanuda,
    el panel solo recarga sus controles si cambia algo de `firmaControl` (`web/src/lib/casa.ts`), que
    por eso lleva `area_id` y `device_id`."""
    monkeypatch.setattr(home_mod, "REGISTRY_DEBOUNCE_S", 0.01)
    ok(put(client, h.sito, role="admin", target="area", area_id="cocina"))
    assert _controls(client, h.jefe, "light.lampara") == YES  # su aparato está en el salón

    def move():
        h.house.data["config/device_registry/list"][0]["area_id"] = "cocina"

        async def go():
            h.house.emit_registry_updated("device")
            await _until(lambda: h.house.home.entity("light.lampara")["area_id"] == "cocina")

        h.house.run(go)

    events = _while_open(client, h.jefe, opened, move, monkeypatch, cut=False)
    assert _types(events) == ["status", "snapshot", "snapshot"]
    (moved,) = [e for e in events[-1][1]["entities"] if e["entity_id"] == "light.lampara"]
    assert (moved["area_id"], moved["device_id"]) == ("cocina", "dev1")
    assert _controls(client, h.jefe, "light.lampara") == NO


# --- Entre autenticar y `listen()` ---


def _rule_row(h):
    return HaRuleRecord(user_id=h.joan_id, target="domain", domain="light", effect="deny")


def _member_row(h):
    return HaRuleRecord(builtin="member", target="domain", domain="light", effect="deny")


RACES = {
    "una regla para él": ("joan", _rule_row),
    "una regla del rol Miembro": ("tele", _member_row),
    "pasa a administrador": ("joan", None),
}


@pytest.mark.parametrize("case", RACES)
def test_a_change_between_authenticating_and_listening_ends_the_stream(client, h, db_engine, monkeypatch, case):
    """El cambio llega después de leer quién es y antes de `listen()`: su corte no encontró a quién
    cortar, así que `_same_view` tiene que notarlo (también una regla, que va en `Client.rules`)."""
    device, row = RACES[case]
    home = client.app.state.ha_home
    real = home.listen

    def listen(*args):
        with Session(db_engine) as s:
            if row is None:
                m = s.get(MembershipRecord, (h.joan_id, "home"))
                m.role = "admin"
                s.add(m)
            else:
                s.add(row(h))
            s.commit()
        home.close_client(device)  # lo que haría la ruta del cambio: aún no hay oyente
        return real(*args)

    monkeypatch.setattr(home, "listen", listen)
    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 0.05)
    r = client.get("/home/ha/stream", headers=h[device])
    assert r.text == "retry: 1000\n\n"  # nada con lo de antes: reconecta y se autentica con lo de ahora
    assert home._listeners == set()
    monkeypatch.setattr(home, "listen", real)
    events = _read(client, h[device])
    assert _types(events) == ["status", "snapshot"]
    if row is None:
        assert "light.taller" in _seen(events)
    else:
        assert _controls(client, h[device]) == NO


def test_revalidate_reads_the_rules_of_now(client, h):
    """`_same_view` compara el `Client` entero: tiene que traer las reglas de ahora, sin caché."""

    async def lookup():
        return (await db_client.revalidate(hash_key("key-joan")))[0]

    before = client.portal.call(lookup)
    assert before.rules is None
    _rule_for_joan(client, h)
    after = client.portal.call(lookup)
    assert after.rules is not None and after.rules.own and after != before
    _rule_gone(client, h)
    assert client.portal.call(lookup) == before
