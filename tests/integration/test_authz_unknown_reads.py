"""Desconocido > member, cerrado (ADR de autorización §2.8, hallazgo A5): un aparato del hogar con
`home:read` ya no ve personas ni aparatos personales; el hogar y sus aparatos, sí."""

import json

import pytest
from sqlmodel import Session, select

from fogar_gateway import access as access_mod
from fogar_gateway.api import system_routes
from fogar_gateway.db.models import AuditEventRecord, ClientRecord
from fogar_gateway.services import events as ev
from fogar_gateway.services.auth import hash_key
from tests.integration.conftest import CLIENT_ID, VALID_KEY
from tests.integration.test_auth import _add_user

SCOPES_HOME = ["conversations:read", "conversations:write", "home:read", "home:control"]
SCOPES_ADMIN = [*SCOPES_HOME, "home:admin"]


def _add(db_engine, name, scopes, user_id=None) -> dict[str, str]:
    with Session(db_engine) as s:
        s.add(ClientRecord(id=name, name=name, key_hash=hash_key(f"key-{name}"), user_id=user_id,
                           scopes=json.dumps(scopes)))
        s.commit()
    return {"authorization": f"Bearer key-{name}"}


@pytest.fixture
def world(client, db_engine):
    """Un hogar con: la tele (hogar, `home:read`: el desconocido), el móvil de la dueña con
    `home:admin`, el de una admin que solo pidió `home:read`, el de un miembro y otro aparato
    del hogar (`altavoz`)."""
    owner_id = _add_user(db_engine, "duena", "owner")
    admin_id = _add_user(db_engine, "admin", "admin")
    member_id = _add_user(db_engine, "miembro", "member")
    return {
        "unknown": _add(db_engine, "tele", SCOPES_HOME),
        "owner": _add(db_engine, "movil-duena", SCOPES_ADMIN, owner_id),
        "admin_no_scope": _add(db_engine, "movil-admin", SCOPES_HOME, admin_id),
        "member": _add(db_engine, "movil-miembro", SCOPES_HOME, member_id),
        "speaker": _add(db_engine, "altavoz", ["conversations:read"]),
        "owner_id": owner_id,
    }


def _ids(r) -> set[str]:
    assert r.status_code == 200, r.text
    return {d["id"] for d in r.json()}


def _audit(db_engine) -> list[AuditEventRecord]:
    with Session(db_engine) as s:
        return list(s.exec(select(AuditEventRecord).order_by(AuditEventRecord.id)).all())


# --- /home/users ---


def test_unknown_does_not_see_the_people(client, world, admin_headers):
    r = client.get("/home/users", headers=world["unknown"])
    # En el cable, el código de siempre (con su cabecera); `insufficient_role` solo va a la auditoría.
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"
    assert 'scope="home:admin"' in r.headers["www-authenticate"]
    assert "duena" not in r.text


def test_owner_with_home_admin_and_the_machine_see_the_people(client, world, admin_headers):
    for headers in (world["owner"], admin_headers):
        r = client.get("/home/users", headers=headers)
        assert r.status_code == 200 and {u["username"] for u in r.json()} == {"duena", "admin", "miembro"}


def test_the_device_decides_too_an_admin_without_home_admin_is_missing_scope(client, world):
    r = client.get("/home/users", headers=world["admin_no_scope"])
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"
    assert 'scope="home:admin"' in r.headers["www-authenticate"]


def test_a_member_has_no_home_read_at_all(client, world):
    r = client.get("/home/users", headers=world["member"])
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"


# --- /home/devices ---


def test_unknown_lists_only_household_devices(client, world, admin_headers):
    household = {CLIENT_ID, "tele", "altavoz"}
    personal = {"movil-duena", "movil-admin", "movil-miembro"}
    assert _ids(client.get("/home/devices", headers=world["unknown"])) == household
    assert _ids(client.get("/home/devices", headers=world["owner"])) == household | personal
    assert _ids(client.get("/home/devices", headers=admin_headers)) == household | personal
    # La admin sin `home:admin` en su aparato tampoco: el aparato manda.
    assert _ids(client.get("/home/devices", headers=world["admin_no_scope"])) == household


def test_device_detail_personal_is_a_404_for_unknown_like_a_missing_one(client, world):
    missing = client.get("/home/devices/no-existe", headers=world["unknown"])
    hidden = client.get("/home/devices/movil-duena", headers=world["unknown"])
    assert (hidden.status_code, hidden.json()) == (missing.status_code, missing.json()) == (
        404, {"detail": "Client not found"})
    assert client.get("/home/devices/altavoz", headers=world["unknown"]).status_code == 200  # del hogar
    assert client.get("/home/devices/movil-duena", headers=world["owner"]).status_code == 200


def test_the_household_integration_still_lists_household_devices_for_announce(client, world, db_engine):
    # La integración de HA: un aparato `ha` del hogar con home:read; `fogar.announce` solo
    # necesita los aparatos del hogar de la lista.
    ha = _add(db_engine, "ha", ["conversations:read", "home:read", "home:announce"])
    listed = client.get("/home/devices", headers=ha).json()
    assert {"tele", "altavoz", CLIENT_ID} <= {d["id"] for d in listed}
    assert all(d["user_id"] is None for d in listed)


# --- /system ---


def test_unknown_does_not_see_sessions_or_access(client, world, admin_headers, monkeypatch):
    system_routes._access_cache = None
    monkeypatch.setattr(access_mod, "collect", lambda *a, **k: [])
    for path in ("/system/sessions", "/system/sessions/x", "/system/access"):
        r = client.get(path, headers=world["unknown"])
        assert r.status_code == 403 and r.json()["detail"] == "missing_scope", path
        assert client.get(path, headers=world["owner"]).status_code in (200, 404), path  # 404: sesión que no existe
        assert client.get(path, headers=admin_headers).status_code in (200, 404), path
    system_routes._access_cache = None


def test_state_hides_who_is_connected_from_unknown_but_keeps_the_count(client, world, admin_headers):
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"token": VALID_KEY, "protocol": 5, "input_mode": "text", "output_mode": ["text"]})
        assert ws.receive_json()["type"] == "ready"
        unknown = client.get("/system/state", headers=world["unknown"]).json()
        owner = client.get("/system/state", headers=world["owner"]).json()
        machine = client.get("/system/state", headers=admin_headers).json()
    assert unknown["sessions"] == [] and unknown["totals"]["sessions_active"] == 1
    assert [s["client_id"] for s in owner["sessions"]] == [CLIENT_ID] == [
        s["client_id"] for s in machine["sessions"]]
    assert owner["totals"]["sessions_active"] == 1
    # El resto de la instantánea sigue para todos.
    assert set(unknown) == set(owner)


def test_state_stream_hides_sessions_from_unknown(client, world, admin_headers):
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"token": VALID_KEY, "protocol": 5, "input_mode": "text", "output_mode": ["text"]})
        assert ws.receive_json()["type"] == "ready"
        first = {}
        for who in ("unknown", "owner"):
            headers = world[who]
            with client.stream("GET", "/system/state/stream", headers=headers) as r:
                assert r.status_code == 200
                line = next(x for x in r.iter_lines() if x.startswith("data: "))
                first[who] = json.loads(line[6:])
    assert first["unknown"]["sessions"] == []
    assert [s["client_id"] for s in first["owner"]["sessions"]] == [CLIENT_ID]


# --- Auditoría de las lecturas sensibles ---


def test_sensitive_reads_are_audited_and_the_filtered_ones_are_not(client, world, db_engine):
    client.get("/home/users", headers=world["unknown"])  # deny: fila
    client.get("/home/devices", headers=world["unknown"])  # recortado: sin fila
    client.get("/home/devices", headers=world["owner"])  # sensitive permitido: fila
    client.get("/home/users", headers=world["owner"])
    rows = [(r.action, r.effect, r.reason, r.actor_kind, r.role, r.device_id) for r in _audit(db_engine)]
    assert rows == [
        ("home.users.list", "deny", "insufficient_role", "unknown", "member", "tele"),
        ("home.devices.personal.read", "allow", None, "person", "owner", "movil-duena"),
        ("home.users.list", "allow", None, "person", "owner", "movil-duena"),
    ]
    assert all(r.level == "sensitive" and r.trace_id for r in _audit(db_engine))


def test_personal_device_detail_by_the_owner_is_audited_with_the_device_id(client, world, db_engine):
    client.get("/home/devices/movil-miembro", headers=world["owner"])
    client.get("/home/devices/altavoz", headers=world["owner"])  # del hogar: no es sensible
    [row] = _audit(db_engine)
    assert (row.action, row.effect, row.resource_type, row.resource_id) == (
        "home.devices.personal.read", "allow", "device", "movil-miembro")


# --- Eventos device_* por /events ---


@pytest.fixture(autouse=True)
def short_streams(monkeypatch):
    monkeypatch.setattr(ev, "STREAM_MAX_S", 1.5)
    monkeypatch.setattr(ev, "KEEPALIVE_S", 0.2)


def _events(lines, until):
    out = []
    for line in lines:
        if line.startswith("data: "):
            data = json.loads(line[6:])
            out.append(data)
            if until(data):
                break
    return out


def _open(stream):
    lines = stream.iter_lines()
    _events(lines, lambda e: e["type"] == "ready")
    return lines


def test_a_personal_device_connecting_is_news_for_the_owner_not_for_the_tele(client, world, admin_headers):
    with (
        client.stream("GET", "/events", headers=world["owner"]) as owner_stream,
        client.stream("GET", "/events", headers=world["unknown"]) as tele_stream,
    ):
        owner_lines, tele_lines = _open(owner_stream), _open(tele_stream)
        # El móvil de un miembro abre su /events: `device_connected` de un aparato personal.
        with client.stream("GET", "/events", headers=world["member"]):
            got = _events(owner_lines, lambda e: e.get("device_id") == "movil-miembro")
            assert got[-1]["type"] == "device_connected"
            # Y para la tele, un aparato del hogar nuevo: llega, y antes no hubo nada del personal.
            marker = client.post("/home/devices", json={"name": "Nuevo"}, headers=admin_headers).json()["id"]
            seen = _events(tele_lines, lambda e: e.get("device_id") == marker)
    assert seen[-1]["type"] == "device_added"
    assert "movil-miembro" not in json.dumps(seen)
    # Del hogar sí: la tele ve conectarse a otro aparato del hogar.


def test_household_device_events_still_reach_the_tele(client, world, db_engine):
    with client.stream("GET", "/events", headers=world["unknown"]) as tele_stream:
        lines = _open(tele_stream)
        with client.stream("GET", "/events", headers=world["speaker"]):
            got = _events(lines, lambda e: e.get("device_id") == "altavoz")
    assert got[-1]["type"] == "device_connected"
