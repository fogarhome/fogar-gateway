"""Tests para /home/devices/* CRUD."""

import pytest
from sqlmodel import Session

from fogar_gateway.core.logging import fingerprint_key
from fogar_gateway.services.auth import hash_key

ADMIN_TOKEN = "test-admin-token"
HEADERS = {"x-admin-token": ADMIN_TOKEN}


@pytest.fixture(autouse=True)
def override_admin_token(monkeypatch):
    from fogar_gateway.core import config

    monkeypatch.setattr(config.settings, "ADMIN_TOKEN", ADMIN_TOKEN)


# `db_engine` es el de tests/integration/conftest.py (SQLite en archivo, una conexión por hilo):
# con `:memory:` + StaticPool el rollback de una tarea de fondo de la app deshacía a veces el
# commit del test (test_legacy_row_with_unknown_client_type_is_still_readable, intermitente).


@pytest.fixture()
def http(db_engine):
    from starlette.testclient import TestClient

    from fogar_gateway.main import app

    with TestClient(app, raise_server_exceptions=True) as c:
        yield c


# --- CREATE ---


def test_create_client_minimal(http):
    r = http.post("/home/devices", json={"name": "ESP32"}, headers=HEADERS)
    assert r.status_code == 201
    data = r.json()
    assert data["name"] == "ESP32"
    assert len(data["client_key"]) > 20
    assert data["is_active"] is True
    assert data["stt_language"] == "es"


def test_create_client_ignores_legacy_barge_in_fields(http):
    """#406: the barge-in left the gateway; an older CLI or web still sending its fields gets
    201 (the fields ignored), not 422."""
    body = {"name": "Old CLI", "barge_in_enabled": False, "barge_in_min_chars": 9}
    r = http.post("/home/devices", json=body, headers=HEADERS)
    assert r.status_code == 201, r.text
    data = r.json()
    assert "barge_in_enabled" not in data and "barge_in_min_chars" not in data


def test_create_client_full(http):
    body = {
        "name": "HA Bridge",
        "client_type": "ha",
        "default_agent": "home",
        "allowed_agents": ["home", "kitchen"],
        "tts_voice": "en_heart",
        "stt_language": "en",
        "silence_timeout_s": 3.5,
    }
    r = http.post("/home/devices", json=body, headers=HEADERS)
    assert r.status_code == 201
    data = r.json()
    assert data["client_type"] == "ha"
    assert data["default_agent"] == "home"
    assert data["allowed_agents"] == ["home", "kitchen"]
    assert data["tts_voice"] == "en_heart"
    assert data["silence_timeout_s"] == 3.5


def test_create_client_with_empty_allowed_agents_denies_all(http):
    """allowed_agents=[] means deny-all (issue #105 semantics) — must round-trip
    as [] through storage, not collapse to None (unrestricted) via a Python
    truthy check on the empty list."""
    r = http.post(
        "/home/devices",
        json={"name": "locked-down", "allowed_agents": []},
        headers=HEADERS,
    )
    assert r.status_code == 201
    assert r.json()["allowed_agents"] == []


# --- LIST ---


def test_list_clients_empty(http):
    r = http.get("/home/devices", headers=HEADERS)
    assert r.status_code == 200
    assert r.json() == []


def test_list_clients_after_creates(http):
    http.post("/home/devices", json={"name": "A"}, headers=HEADERS)
    http.post("/home/devices", json={"name": "B"}, headers=HEADERS)
    r = http.get("/home/devices", headers=HEADERS)
    assert r.status_code == 200
    assert len(r.json()) == 2


# --- GET ---


def test_get_client(http):
    created = http.post("/home/devices", json={"name": "X"}, headers=HEADERS).json()
    r = http.get(f"/home/devices/{created['id']}", headers=HEADERS)
    assert r.status_code == 200
    assert r.json()["id"] == created["id"]


def test_get_client_not_found(http):
    r = http.get("/home/devices/nonexistent", headers=HEADERS)
    assert r.status_code == 404


# --- SIN CLAVES EN LECTURA (#293) ---


def test_read_endpoints_never_return_client_key(http):
    created = http.post("/home/devices", json={"name": "K"}, headers=HEADERS).json()
    key, cid = created["client_key"], created["id"]
    responses = [
        http.get("/home/devices", headers=HEADERS),
        http.get(f"/home/devices/{cid}", headers=HEADERS),
        http.patch(f"/home/devices/{cid}", json={"name": "K2"}, headers=HEADERS),
    ]
    for r in responses:
        assert r.status_code == 200
        assert key not in r.text
        assert "client_key" not in r.text
    fp = fingerprint_key(key)
    assert responses[0].json()[0]["key_fp"] == fp
    assert responses[1].json()["key_fp"] == fp
    assert responses[2].json()["key_fp"] == fp


def test_rotate_key_returns_new_key_and_fp(http):
    cid = http.post("/home/devices", json={"name": "R"}, headers=HEADERS).json()["id"]
    data = http.post(f"/home/devices/{cid}/rotate-key", headers=HEADERS).json()
    assert data["key_fp"] == fingerprint_key(data["client_key"])


# --- PATCH ---


def test_patch_client_name(http):
    created = http.post("/home/devices", json={"name": "Old"}, headers=HEADERS).json()
    r = http.patch(f"/home/devices/{created['id']}", json={"name": "New"}, headers=HEADERS)
    assert r.status_code == 200
    assert r.json()["name"] == "New"


def test_patch_client_config(http):
    created = http.post("/home/devices", json={"name": "C"}, headers=HEADERS).json()
    r = http.patch(
        f"/home/devices/{created['id']}",
        json={"tts_voice": "en_heart", "push_enabled": False},
        headers=HEADERS,
    )
    assert r.status_code == 200
    assert r.json()["tts_voice"] == "en_heart"
    assert r.json()["push_enabled"] is False


def test_patch_deactivate(http):
    created = http.post("/home/devices", json={"name": "D"}, headers=HEADERS).json()
    r = http.patch(f"/home/devices/{created['id']}", json={"is_active": False}, headers=HEADERS)
    assert r.json()["is_active"] is False


@pytest.mark.parametrize("method, path, body", [
    ("patch", "", {"name": "New"}),
    ("post", "/rotate-key", None),
])
def test_a_write_to_a_device_deleted_meanwhile_is_404(http, db_engine, monkeypatch, method, path, body):
    """#379: a person's removal cascades to their devices; if it lands between the route reading
    the row and writing it, the UPDATE matches nothing (StaleDataError): 404, with no `home.*` audit row
    and no false audit alarm (not 503 `audit_unavailable`, not 500)."""
    from sqlmodel import col, func, select

    from fogar_gateway.api import home_routes
    from fogar_gateway.db.models import AuditEventRecord, ClientRecord
    from fogar_gateway.services import audit

    created = http.post("/home/devices", json={"name": "Gone"}, headers=HEADERS).json()
    real = home_routes._get_device_for

    def read_then_delete(session, client_id, actor, action_id):
        found = real(session, client_id, actor, action_id)
        with Session(db_engine) as other:
            other.delete(other.get(ClientRecord, client_id))
            other.commit()
        return found

    def audit_rows():
        with Session(db_engine) as s:
            return s.exec(
                select(func.count()).select_from(AuditEventRecord).where(col(AuditEventRecord.action).like("home.%"))
            ).one()

    monkeypatch.setattr(home_routes, "_get_device_for", read_then_delete)
    rows, failed = audit_rows(), audit.counters["failed"]
    r = getattr(http, method)(f"/home/devices/{created['id']}{path}", json=body, headers=HEADERS)
    assert r.status_code == 404, r.text
    assert audit_rows() == rows
    assert audit.counters["failed"] == failed



# --- DELETE ---


def test_delete_client(http):
    created = http.post("/home/devices", json={"name": "Del"}, headers=HEADERS).json()
    r = http.delete(f"/home/devices/{created['id']}", headers=HEADERS)
    assert r.status_code == 204
    r2 = http.get(f"/home/devices/{created['id']}", headers=HEADERS)
    assert r2.status_code == 404


# --- ROTATE KEY ---


def test_rotate_key(http):
    created = http.post("/home/devices", json={"name": "R"}, headers=HEADERS).json()
    old_key = created["client_key"]
    r = http.post(f"/home/devices/{created['id']}/rotate-key", headers=HEADERS)
    assert r.status_code == 200
    new_key = r.json()["client_key"]
    assert new_key != old_key
    assert len(new_key) > 20


# --- AUTH ---


def test_missing_token_returns_401(http):
    r = http.get("/home/devices")
    assert r.status_code == 401


def test_wrong_token_returns_401(http):
    r = http.get("/home/devices", headers={"x-admin-token": "bad"})
    assert r.status_code == 401


# --- tool_calls_enabled ---


def test_create_client_tool_calls_enabled_defaults_false(http):
    r = http.post("/home/devices", json={"name": "T"}, headers=HEADERS)
    assert r.status_code == 201
    assert r.json()["tool_calls_enabled"] is False


def test_create_client_tool_calls_enabled_explicit_true(http):
    r = http.post("/home/devices", json={"name": "T", "tool_calls_enabled": True}, headers=HEADERS)
    assert r.status_code == 201
    assert r.json()["tool_calls_enabled"] is True


def test_patch_client_tool_calls_enabled(http):
    created = http.post("/home/devices", json={"name": "C"}, headers=HEADERS).json()
    r = http.patch(
        f"/home/devices/{created['id']}",
        json={"tool_calls_enabled": True},
        headers=HEADERS,
    )
    assert r.status_code == 200
    assert r.json()["tool_calls_enabled"] is True


# --- system_prompt_extra removed (#100) ---
# `ClientCreate`/`ClientUpdate` have no `model_config` overriding pydantic's
# default `extra="ignore"` behavior, so an unrecognized field in the request
# body is silently dropped rather than rejected with 422.


def test_create_client_ignores_system_prompt_extra(http):
    r = http.post(
        "/home/devices",
        json={"name": "Legacy", "system_prompt_extra": "Habla en inglés"},
        headers=HEADERS,
    )
    assert r.status_code == 201
    data = r.json()
    assert "system_prompt_extra" not in data


def test_patch_client_ignores_system_prompt_extra(http):
    created = http.post("/home/devices", json={"name": "Legacy"}, headers=HEADERS).json()
    r = http.patch(
        f"/home/devices/{created['id']}",
        json={"system_prompt_extra": "Habla en inglés"},
        headers=HEADERS,
    )
    assert r.status_code == 200
    assert "system_prompt_extra" not in r.json()


@pytest.mark.parametrize("client_type", ["ha", "esp32", "web", "app", "screen"])
def test_create_client_accepts_known_client_types(http, client_type):
    r = http.post("/home/devices", json={"name": "X", "client_type": client_type}, headers=HEADERS)
    assert r.status_code == 201
    assert r.json()["client_type"] == client_type


def test_create_client_rejects_unknown_client_type(http):
    r = http.post("/home/devices", json={"name": "X", "client_type": "esp23"}, headers=HEADERS)
    assert r.status_code == 422


def test_create_client_rejects_unknown_output_mode(http):
    r = http.post(
        "/home/devices", json={"name": "X", "output_mode": ["audio", "video"]}, headers=HEADERS
    )
    assert r.status_code == 422


def test_create_client_accepts_known_output_modes(http):
    r = http.post(
        "/home/devices",
        json={"name": "X", "output_mode": ["audio", "text", "status"]},
        headers=HEADERS,
    )
    assert r.status_code == 201
    assert r.json()["output_mode"] == ["audio", "text", "status"]


def test_patch_client_rejects_unknown_client_type_and_output_mode(http):
    created = http.post("/home/devices", json={"name": "X"}, headers=HEADERS).json()
    url = f"/home/devices/{created['id']}"
    assert http.patch(url, json={"client_type": "toaster"}, headers=HEADERS).status_code == 422
    assert http.patch(url, json={"output_mode": ["smell"]}, headers=HEADERS).status_code == 422
    # El rechazo no debe haber mutado nada.
    assert http.get(url, headers=HEADERS).json()["client_type"] is None


def test_legacy_row_with_unknown_client_type_is_still_readable(http, db_engine):
    """Filas antiguas con una etiqueta libre no deben romper GET (solo se valida la entrada)."""
    from fogar_gateway.db.models import ClientRecord

    with Session(db_engine) as s:
        rec = ClientRecord(name="Old", key_hash=hash_key("legacy-key"), client_type="e2e-test")
        s.add(rec)
        s.commit()
        client_id = rec.id
    r = http.get(f"/home/devices/{client_id}", headers=HEADERS)
    assert r.status_code == 200
    assert r.json()["client_type"] == "e2e-test"


def test_the_db_never_holds_a_client_key(http, db_engine):
    """M20: solo el SHA-256 de la clave; la clave sale una vez (crear, rotar) y nunca se guarda."""
    from sqlalchemy import text

    created = http.post("/home/devices", json={"name": "A"}, headers=HEADERS).json()
    rotated = http.post(f"/home/devices/{created['id']}/rotate-key", headers=HEADERS).json()
    imported = "imported-key-" + "x" * 32
    r = http.post("/home/devices", json={"name": "B", "client_key": imported}, headers=HEADERS)
    assert r.status_code == 201
    with db_engine.connect() as c:
        dump = "\n".join(c.connection.iterdump())
    for key in (created["client_key"], rotated["client_key"], imported):
        assert key not in dump
    with db_engine.connect() as c:
        hashes = set(c.execute(text("SELECT key_hash FROM clients")).scalars())
    assert {hash_key(rotated["client_key"]), hash_key(imported)} <= hashes
    assert hash_key(created["client_key"]) not in hashes  # la rotada ya no vale
