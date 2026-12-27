"""Qué aparatos están conectados (#473): `connected`/`connected_since` en `/home/devices` y los
eventos `device_*` por `/events`, solo para quien puede leer `/home/devices`."""

import json
from datetime import UTC, datetime

import pytest
from sqlmodel import Session

from fogar_gateway.db.models import ClientRecord
from fogar_gateway.services import events as ev
from fogar_gateway.services import presence as presence_mod
from fogar_gateway.services.auth import hash_key
from tests.integration.conftest import CLIENT_ID, VALID_KEY, chose_her_own

WATCHER_ID = "ha_casa"
WATCHER_KEY = "fgr_ha-watcher-key-0123456789"
WATCHER = {"authorization": f"Bearer {WATCHER_KEY}"}
BLIND_ID = "tablet"
BLIND_KEY = "fgr_blind-key-0123456789"
BLIND = {"authorization": f"Bearer {BLIND_KEY}"}
SPEAKER = {"authorization": f"Bearer {VALID_KEY}"}
# El móvil de una dueña con `home:admin`: puede leer los aparatos personales (el del hogar, no).
OWNER_ID = "movil-duena"
OWNER_KEY = "fgr_owner-key-0123456789"
OWNER = {"authorization": f"Bearer {OWNER_KEY}"}


def _add(db_engine, client_id, key, *, client_type=None, scopes, user_id=None):
    with Session(db_engine) as s:
        s.add(ClientRecord(
            id=client_id, name=client_id, key_hash=hash_key(key), is_active=True,
            client_type=client_type, scopes=json.dumps(scopes), user_id=user_id,
        ))
        s.commit()


@pytest.fixture(autouse=True)
def short_streams(monkeypatch):
    monkeypatch.setattr(ev, "STREAM_MAX_S", 1.5)
    monkeypatch.setattr(ev, "KEEPALIVE_S", 0.2)


@pytest.fixture
def devices(client, db_engine):
    _add(db_engine, WATCHER_ID, WATCHER_KEY, client_type="ha",
         scopes=["conversations:read", "conversations:write", "home:read", "homeassistant:bridge"])
    _add(db_engine, BLIND_ID, BLIND_KEY, scopes=["conversations:read", "conversations:write"])
    return client


def _hs(output_mode=("text",)):
    return {"protocol": 5, "token": VALID_KEY, "input_mode": "text", "output_mode": list(output_mode)}


def _ready(ws):
    while ws.receive_json().get("type") != "ready":
        pass


def _events(lines, until=None):
    out = []
    for line in lines:
        if line.startswith("data: "):
            data = json.loads(line[6:])
            out.append(data)
            if until is not None and until(data):
                break
    return out


def _open(stream):
    lines = stream.iter_lines()
    assert _events(lines, until=lambda e: e["type"] == "ready")[-1]["type"] == "ready"
    return lines


def _device(client, client_id, headers):
    r = client.get(f"/home/devices/{client_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _listed(client, client_id, headers):
    r = client.get("/home/devices", headers=headers)
    assert r.status_code == 200
    return next(d for d in r.json() if d["id"] == client_id)


def test_connected_follows_the_voice_session(devices, admin_headers):
    before = _device(devices, CLIENT_ID, admin_headers)
    assert before["connected"] is False and before["connected_since"] is None
    with devices.websocket_connect("/ws/stream") as ws:
        ws.send_json(_hs())
        _ready(ws)
        now = _listed(devices, CLIENT_ID, WATCHER)  # con home:read basta
        assert now["connected"] is True
        since = datetime.fromisoformat(now["connected_since"].replace("Z", "+00:00"))
        assert (datetime.now(UTC) - since).total_seconds() < 30
        assert _device(devices, CLIENT_ID, admin_headers)["connected_since"] == now["connected_since"]
        # Otra sesión del mismo aparato no reinicia la racha
        with devices.websocket_connect("/ws/stream") as ws2:
            ws2.send_json(_hs())
            _ready(ws2)
            assert _listed(devices, CLIENT_ID, WATCHER)["connected_since"] == now["connected_since"]
    after = _device(devices, CLIENT_ID, admin_headers)
    assert after["connected"] is False and after["connected_since"] is None


def test_watcher_gets_connected_and_disconnected(devices):
    with devices.stream("GET", "/events", headers=WATCHER) as stream:
        lines = _open(stream)
        with devices.websocket_connect("/ws/stream") as ws:
            ws.send_json(_hs())
            _ready(ws)
            got = _events(
                lines,
                until=lambda e: e["type"] == "device_connected" and e["device_id"] == CLIENT_ID,
            )
        # Su propio /events también cuenta: el suyo llega antes
        assert {"type": "device_connected", "device_id": WATCHER_ID} in [
            {k: e[k] for k in ("type", "device_id")} for e in got
        ]
        connected = got[-1]
        assert connected["device_id"] == CLIENT_ID and connected["connected_since"]
        assert set(connected) == {"type", "device_id", "connected_since"}
        got = _events(lines, until=lambda e: e["type"] == "device_disconnected")
    assert got[-1] == {"type": "device_disconnected", "device_id": CLIENT_ID}  # sin margen: ya


def test_events_without_home_read_get_no_device_events(devices, admin_headers):
    with devices.stream("GET", "/events", headers=BLIND) as stream:
        lines = _open(stream)
        with devices.websocket_connect("/ws/stream") as ws:
            ws.send_json(_hs())
            _ready(ws)
        r = devices.post("/home/devices", json={"name": "Nuevo"}, headers=admin_headers)
        assert r.status_code == 201
        got = _events(lines)  # hasta que el stream se acaba (STREAM_MAX_S)
    assert not [e for e in got if e["type"].startswith("device_")]


def test_device_added_updated_removed(devices, admin_headers):
    with devices.stream("GET", "/events", headers=WATCHER) as stream:
        lines = _open(stream)
        r = devices.post("/home/devices", json={"name": "Altavoz cocina"}, headers=admin_headers)
        assert r.status_code == 201
        new_id = r.json()["id"]
        added = _events(lines, until=lambda e: e["type"] == "device_added")[-1]
        assert added["device_id"] == new_id
        device = added["device"]
        assert device["name"] == "Altavoz cocina" and device["connected"] is False
        assert "client_key" not in device and "key_hash" not in device  # nunca la clave
        assert device == _device(devices, new_id, admin_headers)

        assert devices.patch(f"/home/devices/{new_id}", json={"name": "Cocina"},
                             headers=admin_headers).status_code == 200
        updated = _events(lines, until=lambda e: e["type"] == "device_updated")[-1]
        assert updated["device_id"] == new_id and updated["device"]["name"] == "Cocina"

        assert devices.delete(f"/home/devices/{new_id}", headers=admin_headers).status_code == 204
        removed = _events(lines, until=lambda e: e["type"] == "device_removed")[-1]
    assert removed == {"type": "device_removed", "device_id": new_id}


def test_pairing_announces_the_new_device(devices, admin_headers):
    opened = devices.post("/home/pairing", json={"client_type": "screen"}, headers=admin_headers)
    assert opened.status_code == 201, opened.text
    code = opened.json()["code"]
    with devices.stream("GET", "/events", headers=WATCHER) as stream:
        lines = _open(stream)
        r = devices.post("/pair", json={"code": code, "name": "Tele"})
        assert r.status_code == 201, r.text
        added = _events(lines, until=lambda e: e["type"] == "device_added")[-1]
    assert added["device_id"] == r.json()["client_id"]
    assert added["device"]["client_type"] == "screen"


def test_device_events_replay_on_resume(devices, admin_headers):
    with devices.stream("GET", "/events", headers=WATCHER) as stream:
        lines = stream.iter_lines()
        last_id = None
        for line in lines:
            if line.startswith("id: "):
                last_id = line[4:]
            if line.startswith("data: "):
                break
    assert last_id is not None
    r = devices.post("/home/devices", json={"name": "Mientras tanto"}, headers=admin_headers)
    assert r.status_code == 201
    with devices.stream("GET", "/events", headers={**WATCHER, "last-event-id": last_id}) as stream:
        got = _events(stream.iter_lines(), until=lambda e: e["type"] == "device_added")
    assert got[-1]["device"]["name"] == "Mientras tanto"


def test_events_stream_counts_with_a_grace(devices, admin_headers, monkeypatch, db_engine):
    monkeypatch.setattr(presence_mod, "EVENTS_GRACE_S", 0.3)
    from fogar_gateway.api import events_routes

    monkeypatch.setattr(events_routes, "EVENTS_GRACE_S", 0.3)
    with Session(db_engine) as s:
        assert s.get(ClientRecord, BLIND_ID).last_seen_at is None
    with devices.stream("GET", "/events", headers=BLIND) as stream:
        _open(stream)
        assert _device(devices, BLIND_ID, admin_headers)["connected"] is True
    # Opción 3: abrir /events (una racha nueva) guarda `last_seen_at`
    with Session(db_engine) as s:
        assert s.get(ClientRecord, BLIND_ID).last_seen_at is not None
    # Recién cerrado, dentro del margen, sigue conectado; pasado, no.
    assert _device(devices, BLIND_ID, admin_headers)["connected"] is True
    import time

    deadline = time.monotonic() + 3
    while _device(devices, BLIND_ID, admin_headers)["connected"] and time.monotonic() < deadline:
        time.sleep(0.1)
    assert _device(devices, BLIND_ID, admin_headers)["connected"] is False


def test_ha_bridge_counts_as_connected(devices, admin_headers):
    with devices.websocket_connect("/ws/ha") as ws:
        ws.send_json({"protocol": 5, "token": WATCHER_KEY})
        assert ws.receive_json()["type"] == "ready"
        assert _device(devices, WATCHER_ID, admin_headers)["connected"] is True
    assert _device(devices, WATCHER_ID, admin_headers)["connected"] is False


@pytest.fixture
def http(mock_services, mock_registry, monkeypatch, db_engine):
    """Sin `X-Real-IP` (el inicio de sesión exige un transporte seguro: loopback sin proxy)."""
    from starlette.testclient import TestClient

    from fogar_gateway.main import app
    from tests.integration.conftest import _configure_app_mocks
    from tests.integration.test_auth import _add_user

    _add(db_engine, WATCHER_ID, WATCHER_KEY, client_type="ha",
         scopes=["conversations:read", "home:read"])
    _add(db_engine, OWNER_ID, OWNER_KEY, user_id=_add_user(db_engine, "duena", "owner"),
         scopes=["conversations:read", "home:read", "home:control", "home:admin"])
    _configure_app_mocks(mock_registry, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        yield c


def test_login_logout_and_deleting_a_person(http, admin_headers):
    pw = "una-contraseña-larga"
    r = http.post("/home/users", json={"username": "ana", "display_name": "Ana", "password": pw,
                                       "role": "member", "allowed_agents": None}, headers=admin_headers)
    assert r.status_code == 201, r.text
    user_id = r.json()["id"]
    chose_her_own(user_id)
    # A5: lo de un aparato personal lo ve quien puede leer los personales (la dueña con `home:admin`);
    # un aparato del hogar con `home:read` (el HA) no recibe nada de él. Para probarlo, tras cada
    # cambio personal el admin crea un aparato del HOGAR: el HA lo recibe, y en su búfer, por
    # orden, no hay nada del personal antes.
    def household_marker(name):
        r = http.post("/home/devices", json={"name": name}, headers=admin_headers)
        assert r.status_code == 201
        return r.json()["id"]

    with (
        http.stream("GET", "/events", headers=OWNER) as owner_stream,
        http.stream("GET", "/events", headers=WATCHER) as ha_stream,
    ):
        owner_lines, ha_lines = _open(owner_stream), _open(ha_stream)
        login = {"username": "ana", "password": pw, "device_name": "Móvil de Ana"}
        r = http.post("/auth/login", json=login)
        assert r.status_code == 201, r.text
        phone = r.json()["client_id"]
        added = _events(owner_lines, until=lambda e: e["type"] == "device_added")[-1]
        assert added["device_id"] == phone and added["device"]["user_id"] == user_id
        r = http.post("/auth/logout", headers={"authorization": f"Bearer {r.json()['token']}"})
        assert r.status_code == 204
        removed = _events(owner_lines, until=lambda e: e["type"] == "device_removed")[-1]
        assert removed == {"type": "device_removed", "device_id": phone}
        marker = household_marker("Altavoz del salón")
        seen = _events(ha_lines, until=lambda e: e.get("device_id") == marker)
        assert seen[-1]["type"] == "device_added"
        assert phone not in json.dumps(seen) and user_id not in json.dumps(seen)
    with (
        http.stream("GET", "/events", headers=OWNER) as owner_stream,
        http.stream("GET", "/events", headers=WATCHER) as ha_stream,
    ):
        owner_lines, ha_lines = _open(owner_stream), _open(ha_stream)
        tablet = http.post("/auth/login", json={**login, "device_name": "Tablet"}).json()["client_id"]
        assert http.delete(f"/home/users/{user_id}", headers=admin_headers).status_code == 204
        removed = _events(owner_lines, until=lambda e: e["type"] == "device_removed")[-1]
        assert removed == {"type": "device_removed", "device_id": tablet}
        marker = household_marker("Altavoz del patio")
        seen = _events(ha_lines, until=lambda e: e.get("device_id") == marker)
        assert tablet not in json.dumps(seen)
