"""`/home/ha` de control (#464, I3): órdenes, lo que cada quien puede, ajustes y registro."""

import asyncio
import json
import logging
import threading
import time

import pytest
from sqlmodel import Session, select

from fogar_gateway.api import ha_control_routes
from fogar_gateway.core.config import settings
from fogar_gateway.db.models import ClientRecord, HaEntityPolicyRecord, HomeActionRecord, HomeRecord
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.departures import _erase_person
from fogar_gateway.services.ha import control
from fogar_gateway.services.ha import home as ha_home
from fogar_gateway.services.stats import gateway_stats
from tests.fakes.fake_ha import T0, FakeHa
from tests.integration.conftest import ADMIN_TOKEN
from tests.integration.test_auth import _add_user
from tests.integration.test_ha_home_api import _until

ADMIN_SCOPES = ["conversations:read", "conversations:write", "home:read", "home:control", "home:admin"]
CONTROL_SCOPES = ["conversations:read", "conversations:write", "home:control"]


def _state(entity_id: str, state: str, attributes: dict | None = None) -> dict:
    return {
        "entity_id": entity_id, "state": state, "attributes": attributes or {},
        "last_changed": T0, "last_updated": T0,
    }


def _house(fake: FakeHa) -> None:
    fake.data["get_states"] = [
        _state("light.salon", "off", {"friendly_name": "Salón", "supported_color_modes": ["brightness"]}),
        _state("lock.entrada", "locked", {"friendly_name": "Entrada"}),
        _state("light.taller", "off", {"supported_color_modes": ["onoff"]}),
        _state("cover.garaje", "closed", {"device_class": "garage", "supported_features": 15}),
    ]
    fake.data["homeassistant/expose_entity/list"] = {
        "exposed_entities": {
            "light.salon": {"conversation": True},
            "lock.entrada": {"conversation": True},
            "light.taller": {"conversation": False},
            "cover.garaje": {"conversation": True},
        }
    }


@pytest.fixture
def house(client):
    """Un HA falso con la casa de prueba, abierto y sincronizado sobre la copia de la app."""
    from fogar_gateway.main import app

    home = app.state.ha_home
    fake = FakeHa(home)
    _house(fake)

    def run(coro_fn):
        return client.portal.call(coro_fn)

    def open_ready():
        async def go():
            fake.open()
            await _until(lambda: home.status == "ready")

        run(go)

    fake.run = run
    fake.open_ready = open_ready
    return fake


@pytest.fixture
def ready(house):
    house.open_ready()
    return house


def _device(db_engine, name: str, scopes: list[str], user_id: str | None = None) -> dict[str, str]:
    key = f"key-{name}"
    with Session(db_engine) as s:
        s.add(ClientRecord(id=name, name=name.title(), key_hash=hash_key(key), user_id=user_id,
                           scopes=json.dumps(scopes)))
        s.commit()
    return {"authorization": f"Bearer {key}"}


@pytest.fixture
def owner(db_engine):
    """El móvil de un dueño que pidió `home:admin`."""
    return _device(db_engine, "movil-sito", ADMIN_SCOPES, _add_user(db_engine, "sito", "owner"))


@pytest.fixture
def member(db_engine):
    return _device(db_engine, "movil-ana", CONTROL_SCOPES, _add_user(db_engine, "ana"))


@pytest.fixture
def tv(db_engine):
    """Un aparato del hogar con `home:control`."""
    return _device(db_engine, "tele", CONTROL_SCOPES)


def _act(client, headers, entity_id: str, action: str, **body):
    return client.post(f"/home/ha/entities/{entity_id}/actions", json={"action": action, **body},
                       headers=headers)


def _calls(fake: FakeHa) -> list[dict]:
    return [p for p in fake.received if p["type"] == "call_service"]


def _rows(db_engine) -> list[HomeActionRecord]:
    with Session(db_engine) as s:
        return list(s.exec(select(HomeActionRecord).order_by(HomeActionRecord.id)).all())


def _gateway_log(caplog) -> str:
    """Lo que loguea el gateway (el cliente HTTP de los tests loguea la URL, con el id)."""
    return "\n".join(
        f"{r.levelname} {r.getMessage()}" for r in caplog.records if r.name.startswith("fogar_gateway")
    )


def _detail(r) -> dict:
    return r.json()["detail"]


# --- La tabla de respuestas ---


def test_missing_scope_not_logged(client, ready, ha_bearer_headers, db_engine):
    # El aparato de prueba solo tiene `conversations:write`.
    r = _act(client, ha_bearer_headers, "light.salon", "turn_on")
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"
    assert 'scope="home:control"' in r.headers["www-authenticate"]
    assert client.post("/home/ha/entities/light.salon/actions", json={"action": "turn_on"}).status_code == 401
    assert _rows(db_engine) == [] and _calls(ready) == []


def test_action_503_when_copy_not_ready(client, admin_headers, db_engine):
    r = _act(client, admin_headers, "light.salon", "turn_on")
    assert r.status_code == 503
    assert _detail(r) == {"code": "ha_unavailable", "status": "disconnected"}
    assert _rows(db_engine) == []


def test_action_entity_gone_is_404(client, ready, admin_headers, db_engine):
    r = _act(client, admin_headers, "light.fantasma", "turn_on")
    assert r.status_code == 404 and _detail(r) == {"code": "entity_not_found"}
    # Estaba y HA la quita entre el `controls` y la orden.
    assert "light.salon" in client.get("/home/ha/controls", headers=admin_headers).json()["entities"]

    async def gone():
        ready.emit_state("light.salon", None)
        await _until(lambda: ready.home.entity("light.salon") is None)

    ready.run(gone)
    r = _act(client, admin_headers, "light.salon", "turn_on")
    assert r.status_code == 404 and _detail(r) == {"code": "entity_not_found"}
    assert _rows(db_engine) == [] and _calls(ready) == []


@pytest.mark.parametrize("entity_id", [
    "light.x%2F..%2Fy", "Light.Salon", "lightsalon", "light.", ".salon", "light.sa lon", "light.salon.x",
    "light.sal%C3%B3n",
])
def test_action_bad_entity_id_is_404(client, ready, admin_headers, db_engine, entity_id, monkeypatch):
    touched: list[str] = []
    monkeypatch.setattr(ha_control_routes.store, "overrides", lambda home_id: touched.append(home_id) or {})
    monkeypatch.setattr(ha_control_routes.store, "record_action", lambda *a: touched.append("record"))
    r = _act(client, admin_headers, entity_id, "turn_on")
    assert r.status_code == 404 and _detail(r) == {"code": "entity_not_found"}, r.text
    r = client.put(f"/home/ha/policies/{entity_id}", json={"mode": "blocked"}, headers=admin_headers)
    assert r.status_code == 404 and _detail(r) == {"code": "entity_not_found"}, r.text
    assert touched == [] and _calls(ready) == [] and _rows(db_engine) == []


def test_bad_entity_id_code_is_stable(client, ready, admin_headers):
    r = _act(client, admin_headers, "Light.Salon", "turn_on")
    assert r.status_code == 404 and _detail(r) == {"code": "entity_not_found"}


def test_unsupported_action_is_422(client, ready, admin_headers, db_engine, caplog):
    caplog.set_level(logging.INFO)
    r = _act(client, admin_headers, "light.salon", "unlock")  # no es del dominio
    assert r.status_code == 422 and _detail(r) == {"code": "unsupported_action"}
    r = _act(client, admin_headers, "lock.entrada", "open")  # la entidad no lo soporta
    assert r.status_code == 422 and _detail(r) == {"code": "unsupported_action"}
    r = _act(client, admin_headers, "light.salon", "DROP TABLE\nx")  # nunca se guarda tal cual
    assert r.status_code == 422 and _detail(r) == {"code": "unsupported_action"}
    assert _rows(db_engine) == []  # no llegó a la política: no se apunta
    assert _calls(ready) == []
    assert gateway_stats.snapshot()["home_assistant"]["actions"] == {"invalid": 3}
    log = _gateway_log(caplog)
    assert "INFO ha: acción client_id=machine domain=light action=unlock outcome=invalid ms=" in log
    assert "INFO ha: acción client_id=machine domain=light action=? outcome=invalid ms=" in log
    assert "DROP TABLE" not in log


def test_invalid_params_is_422_without_the_value(client, ready, admin_headers, db_engine, caplog):
    caplog.set_level(logging.DEBUG)
    r = _act(client, admin_headers, "light.salon", "turn_on", params={"brightness_pct": "secreto-40"})
    assert r.status_code == 422
    assert _detail(r) == {"code": "invalid_params", "field": "brightness_pct", "error": "type"}
    r = _act(client, admin_headers, "light.salon", "turn_on", params={"brightness_pct": 400})
    assert _detail(r) == {"code": "invalid_params", "field": "brightness_pct", "error": "range"}
    r = _act(client, admin_headers, "light.salon", "turn_on", params={"brightness_pct": True})
    assert _detail(r) == {"code": "invalid_params", "field": "brightness_pct", "error": "type"}
    # Un `code` no existe en el catálogo.
    r = _act(client, admin_headers, "lock.entrada", "lock", params={"code": "1234"})
    assert _detail(r) == {"code": "invalid_params", "field": "code", "error": "unknown"}
    # Una clave que no parece un nombre de parámetro no se devuelve.
    r = _act(client, admin_headers, "light.salon", "turn_on", params={"Clave Rara <script>": 1})
    assert _detail(r) == {"code": "invalid_params", "field": "params", "error": "unknown"}
    r = client.post("/home/ha/entities/light.salon/actions", headers={**admin_headers, "content-type": "application/json"},
                    content='{"action": "turn_on", "params": {"brightness_pct": NaN}}')
    assert _detail(r) == {"code": "invalid_params", "field": "brightness_pct", "error": "type"}
    assert "secreto-40" not in caplog.text and "Clave Rara" not in caplog.text and "1234" not in caplog.text
    assert _rows(db_engine) == [] and _calls(ready) == []  # no llegó a la política
    assert gateway_stats.snapshot()["home_assistant"]["actions"] == {"invalid": 6}


@pytest.mark.parametrize("content, field, error", [
    ("no es json", "body", "type"),
    ("[1, 2]", "body", "type"),
    ("{}", "action", "missing"),
    ('{"action": 7}', "action", "type"),
    ('{"action": "turn_on", "params": [1]}', "params", "type"),
    ('{"action": "turn_on", "confirm": "si"}', "confirm", "type"),
    ('{"action": "turn_on", "confirm": 1}', "confirm", "type"),
    ('{"action": "turn_on", "code": "1234"}', "body", "unknown"),
])
def test_invalid_body_is_422(client, ready, admin_headers, db_engine, caplog, content, field, error):
    caplog.set_level(logging.DEBUG)
    r = client.post("/home/ha/entities/light.salon/actions", content=content,
                    headers={**admin_headers, "content-type": "application/json"})
    assert r.status_code == 422, r.text
    assert _detail(r) == {"code": "invalid_params", "field": field, "error": error}
    assert "1234" not in caplog.text and "no es json" not in caplog.text
    assert _calls(ready) == [] and _rows(db_engine) == []


def test_invalid_body_comes_after_503_and_404(client, house, admin_headers):
    post = lambda eid: client.post(f"/home/ha/entities/{eid}/actions", content="x", headers=admin_headers)  # noqa: E731
    assert post("light.salon").status_code == 503
    house.open_ready()
    assert post("light.fantasma").status_code == 404
    assert post("light.salon").status_code == 422


def test_admin_turns_on_light(client, ready, admin_headers, db_engine, caplog):
    caplog.set_level(logging.INFO)
    r = _act(client, admin_headers, "light.salon", "turn_on", params={"brightness_pct": 40})
    assert r.status_code == 200 and r.json() == {"ok": True}
    [call] = _calls(ready)
    assert {k: v for k, v in call.items() if k != "id"} == {
        "type": "call_service", "domain": "light", "service": "turn_on",
        "service_data": {"brightness_pct": 40}, "target": {"entity_id": "light.salon"},
    }
    [row] = _rows(db_engine)
    assert (row.entity_id, row.action, row.outcome, row.reason) == ("light.salon", "turn_on", "ok", None)
    assert (row.client_id, row.user_id, row.home_id) == (None, None, "home")  # la máquina
    log = _gateway_log(caplog)
    assert "INFO ha: acción client_id=machine domain=light action=turn_on outcome=ok ms=" in log
    assert "light.salon" not in log and "Salón" not in log and "brightness" not in log and "salon" not in log
    assert gateway_stats.snapshot()["home_assistant"]["actions"] == {"ok": 1}


def test_entity_id_only_at_debug(client, ready, admin_headers, caplog):
    caplog.set_level(logging.DEBUG, logger=control.__name__)
    assert _act(client, admin_headers, "light.salon", "turn_on").status_code == 200
    with_id = [r for r in caplog.records
               if r.name.startswith("fogar_gateway") and "light.salon" in r.getMessage()]
    assert with_id and all(r.levelno == logging.DEBUG for r in with_id)


def test_person_action_is_recorded_with_device_and_user(client, ready, owner, db_engine, caplog):
    caplog.set_level(logging.INFO)
    assert _act(client, owner, "light.salon", "toggle").status_code == 200
    [row] = _rows(db_engine)
    assert row.client_id == "movil-sito" and row.user_id is not None
    assert "ha: acción client_id=movil-sito domain=light action=toggle outcome=ok" in caplog.text


def test_admin_unlock_needs_confirm(client, ready, owner, admin_headers, db_engine):
    for headers in (owner, admin_headers):
        r = _act(client, headers, "lock.entrada", "unlock")
        assert r.status_code == 409 and _detail(r) == {"code": "confirmation_required"}
        r = _act(client, headers, "lock.entrada", "unlock", confirm=False)
        assert r.status_code == 409
    assert _calls(ready) == []
    r = _act(client, owner, "lock.entrada", "unlock", confirm=True)
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert [c["service"] for c in _calls(ready)] == ["unlock"]
    assert [(x.outcome, x.reason) for x in _rows(db_engine)] == [("confirmation_required", None)] * 4 + [("ok", None)]


def test_household_control_light_ok_lock_denied(client, ready, tv, db_engine):
    assert _act(client, tv, "light.salon", "turn_on").status_code == 200
    assert _act(client, tv, "lock.entrada", "lock").status_code == 200  # cerrar es cotidiano
    for confirm in (False, True):
        r = _act(client, tv, "lock.entrada", "unlock", confirm=confirm)
        assert r.status_code == 403
        assert _detail(r) == {"code": "action_not_allowed", "reason": "delicate_requires_admin"}
    assert [c["service"] for c in _calls(ready)] == ["turn_on", "lock"]
    rows = _rows(db_engine)
    assert [(x.outcome, x.reason) for x in rows[2:]] == [("denied", "delicate_requires_admin")] * 2
    assert {x.client_id for x in rows} == {"tele"} and {x.user_id for x in rows} == {None}


def test_member_not_exposed_does_not_exist(client, ready, member, owner, db_engine):
    # Lo no expuesto no existe para un `limited`: el mismo 404 que una entidad inventada, también
    # con una acción o un cuerpo que valdrían 422 (no se sondea), y sin fila en el registro.
    ghost = _act(client, member, "light.fantasma", "turn_on")
    for r in (
        _act(client, member, "light.taller", "turn_on"),
        _act(client, member, "light.taller", "vuela"),
        client.post("/home/ha/entities/light.taller/actions", content="x", headers=member),
    ):
        assert r.status_code == 404 and r.json() == ghost.json()
        assert _detail(r) == {"code": "entity_not_found"}
    assert _calls(ready) == [] and _rows(db_engine) == []
    assert _act(client, member, "light.salon", "turn_on").status_code == 200
    assert _act(client, owner, "light.taller", "turn_on").status_code == 200  # un admin no depende de eso


def test_member_denied_when_expose_unknown(client, house, member, tv, owner):
    house.fail("homeassistant/expose_entity/list", "unauthorized")
    house.open_ready()
    assert house.home.entity("light.salon")["exposed"] is None
    for headers in (member, tv):  # sin saber la exposición, para un `limited` no existe
        r = _act(client, headers, "light.salon", "turn_on")
        assert r.status_code == 404 and _detail(r) == {"code": "entity_not_found"}
    assert _calls(house) == []
    assert _act(client, owner, "light.salon", "turn_on").status_code == 200


def test_blocked_entity(client, ready, owner, admin_headers, tv, db_engine):
    r = client.put("/home/ha/policies/light.salon", json={"mode": "blocked"}, headers=owner)
    assert r.status_code == 200, r.text
    for headers in (owner, admin_headers, tv):
        r = _act(client, headers, "light.salon", "turn_on", confirm=True)
        assert r.status_code == 403 and _detail(r) == {"code": "action_not_allowed", "reason": "entity_blocked"}
    assert _calls(ready) == []
    assert client.delete("/home/ha/policies/light.salon", headers=owner).status_code == 200
    assert _act(client, owner, "light.salon", "turn_on").status_code == 200


def test_unknown_stored_mode_counts_as_blocked(client, ready, owner, db_engine):
    with Session(db_engine) as s:
        s.add(HaEntityPolicyRecord(
            home_id="home", entity_id="light.salon", mode="del_futuro", updated_by_actor="machine"
        ))
        s.commit()
    r = _act(client, owner, "light.salon", "turn_on", confirm=True)
    assert r.status_code == 403 and _detail(r)["reason"] == "entity_blocked"
    [row] = client.get("/home/ha/policies", headers=owner).json()["policies"]
    assert (row["entity_id"], row["mode"], row["known"]) == ("light.salon", "del_futuro", False)


def test_all_delicate_entity(client, ready, owner, tv):
    r = client.put("/home/ha/policies/light.salon", json={"mode": "all_delicate"}, headers=owner)
    assert r.status_code == 200
    r = _act(client, owner, "light.salon", "turn_on")
    assert r.status_code == 409 and _detail(r) == {"code": "confirmation_required"}
    assert _act(client, owner, "light.salon", "turn_on", confirm=True).status_code == 200
    r = _act(client, tv, "light.salon", "turn_on", confirm=True)
    assert r.status_code == 403 and _detail(r)["reason"] == "delicate_requires_admin"


def test_policy_failure_denies(client, ready, owner, monkeypatch, db_engine):
    def boom(*a, **kw):
        raise RuntimeError("nunca sale")

    monkeypatch.setattr("fogar_gateway.services.ha.policy.decide", boom)
    r = _act(client, owner, "light.salon", "turn_on", confirm=True)
    assert r.status_code == 403 and _detail(r) == {"code": "action_not_allowed", "reason": "policy_error"}
    assert _calls(ready) == []
    assert [(x.outcome, x.reason) for x in _rows(db_engine)] == [("denied", "policy_error")]


def test_security_floor_holds_even_if_the_catalog_says_everyday(client, ready, owner, tv, monkeypatch):
    # ADR §2.4: el suelo `sensitive` de cerraduras y garaje es regla de la política, no solo el
    # nivel del catálogo. Con el catálogo «equivocado», sigue sin abrirse para un aparato del hogar.
    from fogar_gateway.services.ha import actions

    monkeypatch.setattr(actions, "level_of", lambda spec, entity: "everyday")
    for entity_id, action in (("lock.entrada", "unlock"), ("cover.garaje", "open_cover")):
        r = _act(client, tv, entity_id, action, confirm=True)
        assert r.status_code == 403 and _detail(r)["reason"] == "delicate_requires_admin"
        assert _act(client, owner, entity_id, action).status_code == 409  # admin: confirmar
    assert _act(client, tv, "lock.entrada", "lock").status_code == 200  # cerrar sigue siendo cotidiano
    rows = client.get("/home/ha/controls", headers=tv).json()["entities"]["lock.entrada"]
    assert {r["action"]: r["decision"] for r in rows}["unlock"] == "deny"
    assert [c["service"] for c in _calls(ready)] == ["lock"]


def test_garage_open_delicate_close_everyday(client, ready, owner, tv):
    assert _act(client, tv, "cover.garaje", "close_cover").status_code == 200
    assert _act(client, tv, "cover.garaje", "stop_cover").status_code == 200
    r = _act(client, tv, "cover.garaje", "open_cover")
    assert r.status_code == 403 and _detail(r)["reason"] == "delicate_requires_admin"
    r = _act(client, tv, "cover.garaje", "set_cover_position", params={"position": 10})
    assert r.status_code == 403 and _detail(r)["reason"] == "delicate_requires_admin"
    assert _act(client, owner, "cover.garaje", "open_cover").status_code == 409
    assert _act(client, owner, "cover.garaje", "open_cover", confirm=True).status_code == 200
    assert [c["service"] for c in _calls(ready)] == ["close_cover", "stop_cover", "open_cover"]


def test_ha_error_message_never_leaks(client, ready, admin_headers, db_engine, caplog):
    caplog.set_level(logging.DEBUG)
    ready.fail("call_service", "home_assistant_error")
    r = _act(client, admin_headers, "light.salon", "turn_on")
    assert r.status_code == 502
    assert _detail(r) == {"code": "ha_action_failed", "ha_code": "home_assistant_error"}
    assert "texto de HA" not in r.text and "texto de HA" not in caplog.text
    # Un código que no es `[a-z_]` llega como `error`: sin `ha_code`.
    ready.fail("call_service", "Código Raro 500")
    r = _act(client, admin_headers, "light.salon", "turn_on")
    assert r.status_code == 502 and _detail(r) == {"code": "ha_action_failed"}
    assert [(x.outcome, x.reason) for x in _rows(db_engine)] == [
        ("ha_action_failed", "home_assistant_error"), ("ha_action_failed", None),
    ]
    assert ready.home.status == "ready"  # un fallo de una orden solo afecta a esa orden


def test_action_timeout_is_504(client, ready, admin_headers, db_engine, monkeypatch):
    monkeypatch.setattr(settings, "HA_WS_REQUEST_TIMEOUT_S", 0.05)
    ready.hold("call_service")
    r = _act(client, admin_headers, "light.salon", "turn_on")
    assert r.status_code == 504 and _detail(r) == {"code": "ha_timeout"}
    assert [(x.outcome, x.reason) for x in _rows(db_engine)] == [("ha_timeout", None)]


def _in_flight(client, fake, headers) -> tuple[threading.Thread, list]:
    """Una orden esperando a HA, en otro hilo."""
    fake.hold("call_service")
    out: list = []
    thread = threading.Thread(target=lambda: out.append(_act(client, headers, "light.salon", "turn_on")))
    thread.start()
    end = time.monotonic() + 5
    while not _calls(fake):
        assert time.monotonic() < end, "la orden no llegó a HA"
        time.sleep(0.005)
    return thread, out


@pytest.mark.parametrize("cut", ["closed", "reopened", "resync", "detached"])
def test_action_tunnel_closed_midflight_is_503(client, ready, admin_headers, db_engine, cut):
    thread, out = _in_flight(client, ready, admin_headers)
    home = ready.home
    started = time.monotonic()

    async def go():
        if cut == "closed":
            home.tunnel_closed(ready.owner, "ha_stopped")
        elif cut == "reopened":
            ready.open()
        elif cut == "resync":
            home.resync()
        else:
            home.bridge_detached(ready.owner)

    ready.run(go)
    thread.join(5)
    assert not thread.is_alive() and time.monotonic() - started < 3  # enseguida, sin esperar 10 s
    [r] = out
    assert r.status_code == 503 and _detail(r)["code"] == "ha_unavailable"
    assert [(x.outcome, x.reason) for x in _rows(db_engine)] == [("ha_unavailable", None)]


def test_audit_failure_does_not_change_the_answer(client, ready, admin_headers, monkeypatch, caplog):
    def boom(*a):
        raise RuntimeError("BD rota con light.salon")

    monkeypatch.setattr(ha_control_routes.store, "record_action", boom)
    r = _act(client, admin_headers, "light.salon", "turn_on")
    assert r.status_code == 200 and len(_calls(ready)) == 1
    assert "RuntimeError" in caplog.text and "BD rota" not in caplog.text


def _user_id(client, admin_headers, username: str) -> str:
    users = client.get("/home/users", headers=admin_headers).json()
    users = users["users"] if isinstance(users, dict) else users
    return next(u["id"] for u in users if u["username"] == username)


def test_retiring_a_device_cuts_its_ha_streams(client, ready, tv, owner, admin_headers):
    home = ready.home
    mine, other = home.listen(True, "tele"), home.listen(False, "movil-sito")
    assert client.patch("/home/devices/tele", json={"is_active": False}, headers=admin_headers).status_code == 200
    assert mine.closed and not other.closed and home._listeners == {other}
    live = home.listen(True, "tele")
    assert client.delete("/home/devices/tele", headers=admin_headers).status_code == 204
    assert live.closed and home._listeners == {other}


def test_changing_a_role_cuts_the_ha_streams_of_their_devices(client, ready, member, owner, admin_headers):
    home = ready.home
    ana, sito = home.listen(True, "movil-ana"), home.listen(False, "movil-sito")
    ana_id = _user_id(client, admin_headers, "ana")
    r = client.patch(f"/home/users/{ana_id}", json={"display_name": "Ana B"}, headers=admin_headers)
    assert r.status_code == 200 and not ana.closed  # sin cambio de rol no se corta nada
    r = client.patch(f"/home/users/{ana_id}", json={"role": "admin"}, headers=admin_headers)
    assert r.status_code == 200 and ana.closed and not sito.closed
    again = home.listen(True, "movil-ana")
    r = client.patch(f"/home/users/{ana_id}", json={"role": "admin"}, headers=admin_headers)
    assert r.status_code == 200 and not again.closed  # el mismo rol: nada que recalcular
    r = client.patch(f"/home/users/{ana_id}", json={"role": "member"}, headers=admin_headers)
    assert r.status_code == 200 and again.closed


def test_the_stream_rereads_who_listens_once_registered(client, ready, member, owner, admin_headers, db_engine):
    """A change between the authentication and `listen()` found nothing to cut: the stream reads the
    device again once listening, and a view that changed makes it reconnect (as `/events`)."""
    from fogar_gateway.api import deps, ha_home_routes

    def same(headers, exposed_only):
        async def go():
            principal = await deps._caller_from_bearer(headers["authorization"])
            return await ha_home_routes._same_view(principal, (exposed_only, False))
        return ready.run(go)

    ana = ready.run(lambda: deps._caller_from_bearer(member["authorization"]))
    assert same(member, True) and same(owner, False)
    eva = _device(db_engine, "movil-eva", ADMIN_SCOPES, _add_user(db_engine, "eva", "admin"))
    assert same(eva, False)
    eva_id = _user_id(client, admin_headers, "eva")
    assert client.patch(f"/home/users/{eva_id}", json={"role": "member"}, headers=admin_headers).status_code == 200
    assert not same(eva, False)  # demoted: now only what is exposed
    assert client.patch("/home/devices/movil-ana", json={"is_active": False}, headers=admin_headers).status_code == 200
    assert not ready.run(lambda: ha_home_routes._same_view(ana, (True, False)))


def test_a_policy_change_tells_every_stream_to_reread_the_controls(client, ready, admin_headers):
    home = ready.home
    listener = home.listen(True, "movil-ana")
    assert client.put("/home/ha/policies/light.salon", json={"mode": "all_delicate"}, headers=admin_headers).status_code == 200
    assert client.delete("/home/ha/policies/light.salon", headers=admin_headers).status_code == 200
    assert [e for _, e in list(listener.queue._queue)] == [{"type": "controls"}] * 2
    listener.close()


async def test_cut_listener_ends_its_stream(monkeypatch):
    from types import SimpleNamespace

    from fogar_gateway.api import ha_home_routes
    from fogar_gateway.api.deps import Caller
    from fogar_gateway.models.schemas import Client
    from fogar_gateway.services.ha.home import HomeAssistantHome

    monkeypatch.setattr(ha_home_routes, "HA_STREAM_MAX_S", 5.0)

    async def same(*_):
        return True

    monkeypatch.setattr(ha_home_routes, "_same_view", same)
    home = HomeAssistantHome()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(ha_home=home)))
    caller = Caller(Client(id="tele", key_hash="h", is_active=True, scopes=frozenset({"home:read"})))
    stream = (await ha_home_routes.get_stream(request, caller, None)).body_iterator
    await anext(stream)  # retry
    await anext(stream)  # status
    home.close_client("tele")
    assert [c async for c in stream] == []  # acaba ya, sin esperar al ping ni al plazo
    assert home._listeners == set()
    await home.aclose()


def test_deleted_person_is_not_shown_as_the_machine(client, ready, member, owner, admin_headers):
    """Borrar a una persona se lleva sus aparatos personales: sus filas pierden `device` y
    `user`, pero `actor` sigue diciendo que fue un aparato, no la máquina."""
    assert _act(client, member, "light.salon", "turn_on").status_code == 200
    assert _act(client, admin_headers, "light.salon", "turn_off").status_code == 200
    assert client.put("/home/ha/policies/light.salon", json={"mode": "all_delicate"},
                      headers=owner).status_code == 200
    users = client.get("/home/users", headers=admin_headers).json()
    users = users["users"] if isinstance(users, dict) else users
    by_name = {u["username"]: u["id"] for u in users}
    # Otro dueño, para poder borrar al que puso el ajuste (siempre queda uno activo).
    r = client.post("/home/users", headers=admin_headers,
                    json={"username": "eva", "display_name": "Eva", "password": "una-clave-larga-1",
                          "role": "owner", "allowed_agents": None})
    assert r.status_code in (200, 201), r.text
    for name in ("ana", "sito"):
        assert client.delete(f"/home/users/{by_name[name]}", headers=admin_headers).status_code == 204
        _erase_person(by_name[name])

    rows = client.get("/home/ha/actions", headers=admin_headers).json()["actions"]
    assert [(x["actor"], x["device"], x["user"]) for x in rows] == [
        ("machine", None, None), ("device", None, None)]
    [policy] = client.get("/home/ha/policies", headers=admin_headers).json()["policies"]
    assert policy["updated_by"] is None and policy["updated_by_actor"] == "device"


def test_device_of_another_home_is_refused(client, ready, db_engine):
    # La copia de HA es una por gateway: la política de “otro hogar” no se aplica a ella.
    with Session(db_engine) as s:
        s.add(HomeRecord(id="otra", name="Otra casa"))
        s.commit()
        s.add(ClientRecord(id="tele-otra", name="Tele", key_hash=hash_key("key-otra"), home_id="otra",
                           scopes=json.dumps(CONTROL_SCOPES)))
        s.commit()
    other = {"authorization": "Bearer key-otra"}
    r = _act(client, other, "light.salon", "turn_on")
    assert r.status_code == 403 and _detail(r) == {"code": "ha_other_home"}
    assert _calls(ready) == []
    assert client.get("/home/ha/controls", headers=other).status_code == 403


# --- GET /controls ---


def test_controls_per_caller(client, ready, owner, tv, member, admin_headers, ha_bearer_headers):
    def controls(headers) -> dict:
        r = client.get("/home/ha/controls", headers=headers)
        assert r.status_code == 200, r.text
        return {eid: {a["action"]: a for a in acts} for eid, acts in r.json()["entities"].items()}

    admin, household = controls(owner), controls(tv)
    assert admin["lock.entrada"]["unlock"] == {
        "action": "unlock", "level": "delicate", "decision": "confirm", "reason": None}
    assert household["lock.entrada"]["unlock"] == {
        "action": "unlock", "level": "delicate", "decision": "deny", "reason": "delicate_requires_admin"}
    assert household["lock.entrada"]["lock"]["decision"] == "allow"
    assert "open" not in admin["lock.entrada"]  # la entidad no lo soporta
    assert list(admin["light.salon"]) == ["turn_on", "turn_off", "toggle"]
    assert admin["light.taller"]["turn_on"]["decision"] == "allow"
    assert "light.taller" not in household  # no expuesta: un no-admin ni la ve
    assert admin["cover.garaje"]["open_cover"]["level"] == "delicate"
    assert admin["cover.garaje"]["close_cover"] == {
        "action": "close_cover", "level": "everyday", "decision": "allow", "reason": None}
    assert controls(member) == household and controls(admin_headers) == admin
    # Con el ajuste de un admin.
    client.put("/home/ha/policies/light.salon", json={"mode": "blocked"}, headers=owner)
    client.put("/home/ha/policies/lock.entrada", json={"mode": "all_delicate"}, headers=owner)
    admin = controls(owner)
    assert admin["light.salon"]["turn_on"]["decision"] == "deny"
    assert admin["light.salon"]["turn_on"]["reason"] == "entity_blocked"
    assert admin["lock.entrada"]["lock"]["decision"] == "confirm"
    assert admin["lock.entrada"]["lock"]["level"] == "everyday"  # el del catálogo
    # Sin `home:read` ni `home:control`.
    r = client.get("/home/ha/controls", headers=ha_bearer_headers)
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"


def test_controls_readable_with_home_read_only(client, ready, admin_headers, monkeypatch):
    r = client.post("/home/devices", json={"name": "Panel", "scopes": ["conversations:write", "home:read"]},
                    headers=admin_headers)
    assert r.status_code == 201
    panel = {"authorization": f"Bearer {r.json()['client_key']}"}

    def no_policy(*a):
        raise AssertionError("sin home:control no se evalúa la política")

    monkeypatch.setattr(ha_control_routes, "decide_entity", no_policy)
    r = client.get("/home/ha/controls", headers=panel)
    assert r.status_code == 200
    entities = r.json()["entities"]
    assert set(entities) >= {"light.salon", "lock.entrada", "cover.garaje"}
    assert "light.taller" not in entities  # no expuesta
    # Ve la casa, pero no puede actuar: lo mismo que le diría el POST.
    for rows in entities.values():
        assert rows and all((x["decision"], x["reason"]) == ("deny", "missing_scope") for x in rows)
    assert entities["light.salon"][0] == {
        "action": "turn_on", "level": "everyday", "decision": "deny", "reason": "missing_scope"}
    assert entities["lock.entrada"][1]["level"] == "delicate"
    r = _act(client, panel, "light.salon", "turn_on")
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"


def test_controls_503_when_not_ready(client, admin_headers):
    r = client.get("/home/ha/controls", headers=admin_headers)
    assert r.status_code == 503 and _detail(r) == {"code": "ha_unavailable", "status": "disconnected"}


# --- Ajustes por entidad ---


def test_policies_admin_only(client, ready, tv, member, owner, admin_headers):
    for headers in (tv, member):
        assert client.put("/home/ha/policies/light.salon", json={"mode": "blocked"}, headers=headers).status_code == 403
        assert client.get("/home/ha/policies", headers=headers).status_code == 403
        assert client.delete("/home/ha/policies/light.salon", headers=headers).status_code == 403
    assert client.get("/home/ha/policies", headers=owner).json()["policies"] == []
    assert client.put("/home/ha/policies/light.salon", json={"mode": "blocked"}, headers=owner).status_code == 200
    assert client.put("/home/ha/policies/lock.entrada", json={"mode": "all_delicate"},
                      headers=admin_headers).status_code == 200
    rows = client.get("/home/ha/policies", headers=admin_headers).json()["policies"]
    assert [(x["entity_id"], x["mode"], x["known"]) for x in rows] == [
        ("light.salon", "blocked", True), ("lock.entrada", "all_delicate", True)]
    assert rows[0]["updated_by"] == {"id": "movil-sito", "name": "Movil-Sito"}
    assert rows[0]["updated_by_actor"] == "device"
    assert rows[1]["updated_by"] is None and rows[1]["updated_by_actor"] == "machine"
    assert rows[0]["updated_at"]


def test_policy_put_validation(client, house, owner):
    put = lambda eid, body: client.put(f"/home/ha/policies/{eid}", json=body, headers=owner)  # noqa: E731
    r = put("light.salon", {"mode": "blocked"})  # sin la copia no se sabe si existe
    assert r.status_code == 503 and _detail(r)["code"] == "ha_unavailable"
    house.open_ready()
    r = put("light.fantasma", {"mode": "blocked"})
    assert r.status_code == 404 and _detail(r) == {"code": "entity_not_found"}
    r = put("Light.Salon", {"mode": "blocked"})
    assert r.status_code == 404 and _detail(r) == {"code": "entity_not_found"}
    for body in ({"mode": "abierto"}, {}, {"mode": 3}, {"mode": "blocked", "otra": 1}):
        r = put("light.salon", body)
        assert r.status_code == 422 and _detail(r)["code"] == "invalid_params", body
    assert client.get("/home/ha/policies", headers=owner).json()["policies"] == []


# --- Lo desconocido pide permiso ---


@pytest.fixture
def unknown(house):
    """La casa de prueba con aparatos que Fogar no sabe qué hacen, y el interruptor de la integración."""
    extra = [("switch.caldera", "mqtt", {}), ("button.timbre", "mqtt", {}), ("scene.noche", "homeassistant", {}),
             ("switch.renombrado", "fogar", {}), ("cover.rara", "mqtt", {"supported_features": 15}),
             ("cover.garaje", "mqtt", None), ("lock.entrada", "mqtt", None)]
    for entity_id, platform, attributes in extra:
        if attributes is not None:
            house.data["get_states"].append(_state(entity_id, "off", attributes))
        house.data["homeassistant/expose_entity/list"]["exposed_entities"][entity_id] = {"conversation": True}
        house.data["config/entity_registry/list"].append(
            {"entity_id": entity_id, "platform": platform, "id": f"reg-{entity_id}", "labels": [],
             "hidden_by": None, "disabled_by": None})
    # Un interruptor de YAML: HA no le da entrada en el registro.
    house.data["get_states"].append(_state("switch.yaml", "off"))
    house.open_ready()
    return house


def _put(client, headers, entity_id: str, mode: str):
    return client.put(f"/home/ha/policies/{entity_id}", json={"mode": mode}, headers=headers)


def test_unknown_asks_until_marked_everyday(client, unknown, owner, tv):
    assert _act(client, owner, "switch.caldera", "turn_on").status_code == 409
    assert _detail(_act(client, tv, "switch.caldera", "turn_on"))["reason"] == "delicate_requires_admin"
    before = client.get("/home/ha/policies", headers=owner).json()
    assert before["unclassified"] == ["button.timbre", "cover.rara", "switch.caldera", "switch.yaml"]
    assert before["classifiable"] == ["button.timbre", "cover.rara", "switch.caldera"]
    assert _put(client, owner, "switch.caldera", "everyday").status_code == 200
    assert _put(client, owner, "button.timbre", "all_delicate").status_code == 200
    after = client.get("/home/ha/policies", headers=owner).json()
    assert after["unclassified"] == ["cover.rara", "switch.yaml"]
    assert [(p["entity_id"], p["mode"], p["known"]) for p in after["policies"]] == [
        ("button.timbre", "all_delicate", True), ("switch.caldera", "everyday", True)]
    assert _act(client, tv, "switch.caldera", "turn_on").status_code == 200
    [row] = [r for r in client.get("/home/ha/controls", headers=tv).json()["entities"]["switch.caldera"]
             if r["action"] == "turn_off"]
    assert (row["level"], row["decision"]) == ("delicate", "allow")  # `level`, el del catálogo


def test_everyday_does_not_survive_the_entity(client, unknown, owner, db_engine):
    assert _put(client, owner, "switch.caldera", "everyday").status_code == 200
    with Session(db_engine) as s:
        s.get(HaEntityPolicyRecord, ("home", "switch.caldera")).registry_id = "el-de-antes"
        s.commit()
    assert _act(client, owner, "switch.caldera", "turn_on").status_code == 409
    assert "switch.caldera" in client.get("/home/ha/policies", headers=owner).json()["unclassified"]


def test_everyday_is_refused_outside_the_unknown(client, unknown, owner, db_engine):
    for entity_id in ("light.salon", "lock.entrada", "cover.garaje", "scene.noche", "switch.renombrado"):
        r = _put(client, owner, entity_id, "everyday")
        assert r.status_code == 422 and _detail(r) == {"code": "not_classifiable"}, entity_id
    r = _put(client, owner, "switch.yaml", "everyday")
    assert r.status_code == 422 and _detail(r) == {"code": "no_registry_id"}
    # Escrita a mano en la BD tampoco abre nada.
    with Session(db_engine) as s:
        for entity_id in ("lock.entrada", "cover.garaje", "scene.noche", "switch.renombrado"):
            s.add(HaEntityPolicyRecord(home_id="home", entity_id=entity_id, mode="everyday",
                                       updated_by_actor="machine", registry_id=f"reg-{entity_id}"))
        s.commit()
    for entity_id, action in (("lock.entrada", "unlock"), ("cover.garaje", "open_cover"), ("scene.noche", "turn_on")):
        assert _act(client, owner, entity_id, action).status_code == 409, entity_id
    r = _act(client, owner, "switch.renombrado", "turn_off", confirm=True)
    assert r.status_code == 403 and _detail(r)["reason"] == "entity_blocked"
    assert _calls(unknown) == []


def test_everyday_needs_to_be_able_to_open_doors(client, unknown, owner, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(ha_control_routes, "held", lambda actor: {"settings"})
        assert _put(client, owner, "switch.caldera", "everyday").status_code == 403
    assert _act(client, owner, "switch.caldera", "turn_on").status_code == 409


def _in_loop(house, fn):
    async def go():
        fn()

    house.run(go)


def _until_status(client, headers, entity_id: str, action: str, status: int, **body):
    deadline = time.monotonic() + 5
    while (r := _act(client, headers, entity_id, action, **body)).status_code != status:
        assert time.monotonic() < deadline, r.text
        time.sleep(0.05)
    return r


def test_everyday_does_not_reach_another_entity_before_the_registry_is_read_again(client, unknown, owner, tv):
    """HA cambia qué hay detrás de un `entity_id` y avisa; releer la lista tarda. Hasta entonces, nadie
    actúa con lo que se sabía del de antes."""
    assert _put(client, owner, "switch.caldera", "everyday").status_code == 200

    def swap():
        unknown.hold("config/entity_registry/list")
        [entry] = [e for e in unknown.data["config/entity_registry/list"] if e["entity_id"] == "switch.caldera"]
        entry["id"] = "otra"
        unknown.emit("entity_registry_updated", {"action": "remove", "entity_id": "switch.caldera"})
        unknown.emit_state("switch.caldera", None)
        unknown.emit("entity_registry_updated", {"action": "create", "entity_id": "switch.caldera"})
        unknown.emit_state("switch.caldera", {"state": "off", "attributes": {}, "last_changed": T0, "last_updated": T0})

    _in_loop(unknown, swap)
    assert _act(client, tv, "switch.caldera", "turn_on").status_code == 404
    time.sleep(ha_home.REGISTRY_DEBOUNCE_S + 0.2)  # la lista ya está pedida, y sin contestar
    assert _act(client, tv, "switch.caldera", "turn_on").status_code == 404
    assert _act(client, tv, "light.salon", "turn_on").status_code == 200  # lo demás sigue igual
    _in_loop(unknown, lambda: unknown.release("config/entity_registry/list"))
    r = _until_status(client, tv, "switch.caldera", "turn_on", 403)
    assert _detail(r)["reason"] == "delicate_requires_admin"


def test_an_update_of_the_same_entity_does_not_take_it_away(client, unknown, owner, tv):
    """HA avisa igual por un nombre nuevo o porque un reproductor cambia lo que sabe hacer: detrás sigue
    lo mismo, así que se puede seguir usando mientras se relee."""
    assert _put(client, owner, "switch.caldera", "everyday").status_code == 200

    def update():
        unknown.hold("config/entity_registry/list")
        for entity_id in ("light.salon", "switch.caldera"):
            unknown.emit("entity_registry_updated", {"action": "update", "entity_id": entity_id, "changes": {}})

    _in_loop(unknown, update)
    assert _act(client, tv, "light.salon", "turn_on").status_code == 200
    assert _act(client, tv, "switch.caldera", "turn_on").status_code == 200


def test_the_own_switch_stays_blocked_while_it_is_renamed(client, unknown, owner, admin_headers):
    def rename():
        [entry] = [e for e in unknown.data["config/entity_registry/list"] if e["entity_id"] == "switch.renombrado"]
        entry["entity_id"] = "switch.nuevo"
        unknown.emit("entity_registry_updated",
                     {"action": "update", "entity_id": "switch.nuevo", "old_entity_id": "switch.renombrado"})
        unknown.emit_state("switch.renombrado", None)
        unknown.emit_state("switch.nuevo", {"state": "on", "attributes": {}, "last_changed": T0, "last_updated": T0})

    _in_loop(unknown, rename)
    for headers in (owner, admin_headers):
        assert _act(client, headers, "switch.nuevo", "turn_off", confirm=True).status_code == 404
    r = _until_status(client, owner, "switch.nuevo", "turn_off", 403, confirm=True)
    assert _detail(r)["reason"] == "entity_blocked"
    assert _calls(unknown) == []


def test_unclassified_is_only_for_who_may_open_doors(client, unknown, owner, monkeypatch):
    """Los ids de lo no expuesto no se cuentan a quien solo tiene los ajustes."""
    monkeypatch.setattr(ha_control_routes, "held", lambda actor: {"settings"})
    body = client.get("/home/ha/policies", headers=owner).json()
    assert body["classifiable"] == [] and body["unclassified"] == []


def test_policies_without_the_copy_have_nothing_to_classify(client, owner):
    assert client.get("/home/ha/policies", headers=owner).json() == {
        "policies": [], "classifiable": [], "unclassified": []}


def test_policy_delete(client, ready, owner):
    r = client.delete("/home/ha/policies/light.salon", headers=owner)
    assert r.status_code == 404 and _detail(r) == {"code": "entity_not_found"}
    client.put("/home/ha/policies/light.salon", json={"mode": "blocked"}, headers=owner)

    async def close():
        ready.home.tunnel_closed(ready.owner, "x")

    ready.run(close)  # la fila de una entidad que ya no está se puede borrar
    assert client.delete("/home/ha/policies/light.salon", headers=owner).status_code == 200
    assert client.delete("/home/ha/policies/light.salon", headers=owner).status_code == 404


# --- Registro ---


def test_actions_list_admin_only_and_paged(client, ready, owner, tv, member, admin_headers):
    assert _act(client, tv, "light.salon", "turn_on").status_code == 200
    assert _act(client, owner, "lock.entrada", "unlock").status_code == 409
    assert _act(client, admin_headers, "light.salon", "turn_off").status_code == 200
    for headers in (tv, member):
        assert client.get("/home/ha/actions", headers=headers).status_code == 403
    rows = client.get("/home/ha/actions", headers=owner).json()["actions"]
    assert [(x["entity_id"], x["action"], x["outcome"]) for x in rows] == [
        ("light.salon", "turn_off", "ok"),
        ("lock.entrada", "unlock", "confirmation_required"),
        ("light.salon", "turn_on", "ok"),
    ]
    assert rows[0]["device"] is None and rows[0]["user"] is None
    assert [x["actor"] for x in rows] == ["machine", "device", "device"]
    assert rows[1]["device"] == {"id": "movil-sito", "name": "Movil-Sito"}
    assert rows[1]["user"]["name"] == "Sito"
    assert rows[2]["device"]["id"] == "tele" and rows[2]["user"] is None
    assert rows[0]["at"] and "params" not in rows[0]
    page = client.get("/home/ha/actions?limit=2", headers=admin_headers).json()["actions"]
    assert [x["id"] for x in page] == [rows[0]["id"], rows[1]["id"]]
    rest = client.get(f"/home/ha/actions?limit=2&before={page[-1]['id']}", headers=owner).json()["actions"]
    assert [x["id"] for x in rest] == [rows[2]["id"]]


def test_actions_list_limits(client, admin_headers, monkeypatch):
    seen: list[tuple] = []
    monkeypatch.setattr(ha_control_routes.store, "list_actions",
                        lambda home_id, before, limit: seen.append((home_id, before, limit)) or [])
    for query in ("", "?limit=0", "?limit=-5", "?limit=200", "?limit=5000", "?before=7&limit=3"):
        assert client.get(f"/home/ha/actions{query}", headers=admin_headers).status_code == 200, query
    assert seen == [("home", None, 50), ("home", None, 1), ("home", None, 1), ("home", None, 200),
                    ("home", None, 200), ("home", 7, 3)]
    for query in ("?before=0", "?before=-1", "?before=x", "?before=1.5", "?limit=x", "?before="):
        r = client.get(f"/home/ha/actions{query}", headers=admin_headers)
        assert r.status_code == 422 and _detail(r)["code"] == "invalid_params", query
    assert len(seen) == 6


# --- Poda ---


def test_actions_are_pruned_every_n_records(client, ready, member, monkeypatch):
    calls: list = []
    monkeypatch.setattr(ha_control_routes.store, "prune", lambda now: calls.append(now) or 0)
    monkeypatch.setattr(control, "ACTIONS_PRUNE_EVERY_ROWS", 2)
    monkeypatch.setattr(control, "_recorded_since_prune", 0)
    for _ in range(3):
        assert _act(client, member, "lock.entrada", "unlock").status_code == 403
    assert len(calls) == 1  # la poda llega con el 2.º apunte, no antes
    assert _act(client, member, "lock.entrada", "unlock").status_code == 403
    assert len(calls) == 2


async def test_prune_loop_prunes_at_start_and_daily(monkeypatch):
    calls: list = []
    sleeps: list[float] = []
    monkeypatch.setattr(ha_control_routes.store, "prune", lambda now: calls.append(now) or 3)

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(ha_control_routes.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await ha_control_routes.prune_actions_loop()
    assert len(calls) == 2 and calls[0].tzinfo is not None
    assert sleeps == [86_400, 86_400] and ha_control_routes.ACTIONS_PRUNE_EVERY_S == 86_400


async def test_prune_loop_survives_a_failure(monkeypatch, caplog):
    calls: list = []

    def prune(now):
        calls.append(now)
        if len(calls) == 1:
            raise RuntimeError("texto que no sale")
        return 0

    async def fake_sleep(seconds: float) -> None:
        if len(calls) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(ha_control_routes.store, "prune", prune)
    monkeypatch.setattr(ha_control_routes.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await ha_control_routes.prune_actions_loop()
    assert len(calls) == 2
    assert "RuntimeError" in caplog.text and "texto que no sale" not in caplog.text


def test_lifespan_runs_and_stops_the_prune(mock_services, mock_registry, monkeypatch):
    from starlette.testclient import TestClient

    from fogar_gateway.main import app
    from tests.integration.conftest import _configure_app_mocks

    _configure_app_mocks(mock_registry, monkeypatch)
    with TestClient(app):
        task = app.state.ha_actions_prune
        assert isinstance(task, asyncio.Task) and not task.done()
    assert task.cancelled()


def test_machine_uses_default_home(client, ready, admin_headers):
    assert ADMIN_TOKEN and _act(client, admin_headers, "light.salon", "turn_on").status_code == 200
