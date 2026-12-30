"""/home/users (M20): usuarios del hogar, siempre con un dueño."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import Session, select
from starlette.testclient import TestClient

from fogar_gateway.db.models import AutomationRecord, ClientRecord, ConversationRecord, UserRecord
from fogar_gateway.main import app
from fogar_gateway.services import departures
from fogar_gateway.services.auth import verify_password
from tests.integration.conftest import _configure_app_mocks, chose_her_own

PW = "contraseña larga"


@pytest.fixture
def http(mock_services, mock_registry, monkeypatch):
    _configure_app_mocks(mock_registry, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        yield c


def _create(http, headers, username, role="member", **extra):
    body = {"username": username, "display_name": username.title(), "password": PW, "role": role,
            "allowed_agents": None, **extra}
    r = http.post("/home/users", json=body, headers=headers)
    if r.status_code == 201:
        chose_her_own(r.json()["id"])
    return r


def _bearer(http, username) -> dict[str, str]:
    r = http.post("/auth/login", json={"username": username, "password": PW, "device_name": "d",
                                       "scopes": ["conversations:write", "home:admin"]})
    assert r.status_code == 201, r.text
    return {"authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture
def owner_id(http, admin_headers):
    return _create(http, admin_headers, "sito", "owner").json()["id"]


def test_create_list_and_password_is_hashed(http, admin_headers, db_engine, owner_id):
    r = _create(http, admin_headers, "  Ana ", agent="Ana")
    assert r.status_code == 201, r.text
    ana = r.json()
    assert ana["username"] == "ana" and ana["role"] == "member" and ana["agent"] == "ana"
    assert {k for k in ana if "password" in k} == {"must_change_password"}  # nunca el hash
    users = http.get("/home/users", headers=admin_headers).json()
    assert [u["username"] for u in users] == ["sito", "ana"]
    with Session(db_engine) as s:
        stored = s.get(UserRecord, ana["id"]).password_hash
    assert PW not in stored and verify_password(PW, stored) and stored not in r.text


@pytest.mark.parametrize(
    "body",
    [
        {"username": "x", "display_name": "X", "password": "corta"},  # < 8
        {"username": "con espacio", "display_name": "X", "password": PW},
        {"username": "x", "display_name": "X", "password": PW, "role": "rey"},
    ],
)
def test_invalid_input_is_422(http, admin_headers, body):
    assert http.post("/home/users", json=body, headers=admin_headers).status_code == 422


def test_duplicate_username_is_409(http, admin_headers, owner_id):
    r = _create(http, admin_headers, "SITO")
    assert r.status_code == 409 and r.json()["detail"] == "username_taken"


def test_the_last_owner_cannot_go(http, admin_headers, owner_id):
    for patch in ({"role": "member"}, {"is_active": False}):
        r = http.patch(f"/home/users/{owner_id}", json=patch, headers=admin_headers)
        assert r.status_code == 409 and r.json()["detail"] == "last_owner"
    r = http.delete(f"/home/users/{owner_id}", headers=admin_headers)
    assert r.status_code == 409
    second = _create(http, admin_headers, "pilar", "owner").json()["id"]
    assert http.patch(f"/home/users/{owner_id}", json={"role": "admin", "allowed_agents": None},
                      headers=admin_headers).status_code == 200
    assert http.delete(f"/home/users/{second}", headers=admin_headers).status_code == 409


def test_an_admin_never_touches_an_owner(http, admin_headers, owner_id):
    admin_id = _create(http, admin_headers, "admi", "admin").json()["id"]
    member_id = _create(http, admin_headers, "ana").json()["id"]
    admin = _bearer(http, "admi")
    for call in (
        lambda: http.patch(f"/home/users/{owner_id}", json={"display_name": "X"}, headers=admin),
        lambda: http.put(f"/home/users/{owner_id}/password", json={"password": "nueva-clave"},
                         headers=admin),
        lambda: http.delete(f"/home/users/{owner_id}", headers=admin),
        lambda: http.patch(f"/home/users/{member_id}", json={"role": "owner"}, headers=admin),
        lambda: _create(http, admin, "otro", "owner"),
    ):
        r = call()
        assert r.status_code == 403 and r.json()["detail"] == "owner_only"
    # Lo demás, sí.
    assert http.patch(f"/home/users/{member_id}", json={"role": "admin"},
                      headers=admin).status_code == 200
    assert _create(http, admin, "nuevo").status_code == 201
    assert http.patch(f"/home/users/{admin_id}", json={"display_name": "Yo"},
                      headers=_bearer(http, "sito")).status_code == 200


def test_an_admin_never_touches_an_owners_device(http, admin_headers, owner_id):
    """El dispositivo personal de un dueño es del dueño: rotar su clave sería entrar como él."""
    _create(http, admin_headers, "admi", "admin")
    admin = _bearer(http, "admi")
    r = http.post("/auth/login", json={"username": "sito", "password": PW, "device_name": "d"})
    device = r.json()["client_id"]
    owner = _bearer(http, "sito")
    for call in (
        lambda: http.post(f"/home/devices/{device}/rotate-key", headers=admin),
        lambda: http.patch(f"/home/devices/{device}", json={"name": "X"}, headers=admin),
        lambda: http.patch(f"/home/devices/{device}", json={"is_active": False}, headers=admin),
        lambda: http.delete(f"/home/devices/{device}", headers=admin),
    ):
        r = call()
        assert r.status_code == 403 and r.json()["detail"] == "owner_only"
    # El dueño y la máquina, sí; y el administrador sigue con los del hogar.
    assert http.patch(f"/home/devices/{device}", json={"name": "Mío"},
                      headers=owner).status_code == 200
    assert http.post(f"/home/devices/{device}/rotate-key", headers=admin_headers).status_code == 200
    home = http.post("/home/devices", json={"name": "tele"}, headers=admin_headers).json()["id"]
    assert http.post(f"/home/devices/{home}/rotate-key", headers=admin).status_code == 200
    assert http.patch(f"/home/devices/{home}", json={"name": "TV"}, headers=admin).status_code == 200
    assert http.delete(f"/home/devices/{home}", headers=admin).status_code == 204


def test_a_member_cannot_manage_users(http, admin_headers, owner_id):
    _create(http, admin_headers, "ana")
    r = http.get("/home/users", headers=_bearer(http, "ana"))
    assert r.status_code == 403


def test_reset_password_is_the_recovery(http, admin_headers, owner_id):
    r = http.put(f"/home/users/{owner_id}/password", json={"password": "otra-mas-larga"},
                 headers=admin_headers)
    assert r.status_code == 204
    bad = http.post("/auth/login", json={"username": "sito", "password": PW, "device_name": "d"})
    assert bad.status_code == 401
    # Provisional: sirve para que la persona elija la suya al entrar.
    good = http.post("/auth/login", json={"username": "sito", "password": "otra-mas-larga", "device_name": "d"})
    assert good.json()["detail"] == "password_change_required"
    good = http.post("/auth/login", json={"username": "sito", "password": "otra-mas-larga", "device_name": "d",
                                          "new_password": "la mia de verdad"})
    assert good.status_code == 201


def test_patch_rejects_null_and_unknown_fields(http, admin_headers, owner_id):
    for body in ({"display_name": None}, {"role": None}, {"password": "x" * 10}):
        r = http.patch(f"/home/users/{owner_id}", json=body, headers=admin_headers)
        assert r.status_code == 422
    r = http.patch(f"/home/users/{owner_id}", json={"agent": None}, headers=admin_headers)
    assert r.status_code == 200 and r.json()["agent"] is None


def test_deactivating_cuts_the_users_devices_now(http, admin_headers, owner_id, monkeypatch):
    member_id = _create(http, admin_headers, "ana").json()["id"]
    token = _bearer(http, "ana")
    revoked: list[str] = []
    monkeypatch.setattr(app.state.client_registry, "for_client",
                        lambda cid: [type("B", (), {"revoke": lambda self: revoked.append(cid)})()],
                        raising=False)
    r = http.patch(f"/home/users/{member_id}", json={"is_active": False}, headers=admin_headers)
    assert r.status_code == 200 and len(revoked) == 1
    assert http.get("/auth/me", headers=token).status_code == 401
    r = http.post("/auth/login", json={"username": "ana", "password": PW, "device_name": "d"})
    assert r.status_code == 401


def test_reactivating_someone_does_not_bring_back_their_old_keys(http, admin_headers, db_engine, owner_id):
    """Desactivar (un móvil robado) retira sus aparatos personales, como retirarlos uno a uno: al
    reactivarla, sus llaves de antes no vuelven a valer y entra otra vez con su contraseña."""
    member_id = _create(http, admin_headers, "ana").json()["id"]
    phone, mac = _bearer(http, "ana"), _bearer(http, "ana")
    tv = http.post("/home/devices", json={"name": "Tele"}, headers=admin_headers).json()["client_key"]
    for active in (False, True):
        r = http.patch(f"/home/users/{member_id}", json={"is_active": active}, headers=admin_headers)
        assert r.status_code == 200, r.text
    for old in (phone, mac):
        assert http.get("/auth/me", headers=old).status_code == 401
        r = http.post("/v1/chat/completions", headers=old, json={"model": "main", "messages": []})
        assert r.status_code == 401
    with Session(db_engine) as s:
        devices = s.exec(select(ClientRecord).where(ClientRecord.user_id == member_id)).all()
    assert len(devices) == 2 and all(d.retired_at is not None for d in devices)
    assert http.get("/auth/me", headers=_bearer(http, "ana")).status_code == 200  # entra de nuevo
    assert http.get("/home", headers={"authorization": f"Bearer {tv}"}).status_code != 401  # los del hogar, igual


def test_reactivating_someone_deactivated_by_an_older_version_does_not_bring_back_their_old_keys(
    http, admin_headers, db_engine, owner_id
):
    """Antes, desactivar solo apagaba `is_active`: sus aparatos siguen sin retirar. Reactivarla los retira."""
    member_id = _create(http, admin_headers, "ana").json()["id"]
    phone = _bearer(http, "ana")
    with Session(db_engine) as s:
        user = s.get(UserRecord, member_id)
        user.is_active = False
        s.add(user)
        s.commit()
    r = http.patch(f"/home/users/{member_id}", json={"is_active": True}, headers=admin_headers)
    assert r.status_code == 200, r.text
    assert http.get("/auth/me", headers=phone).status_code == 401
    assert http.get("/auth/me", headers=_bearer(http, "ana")).status_code == 200


def test_deleting_a_user_takes_their_devices_and_private_conversations(
    http, admin_headers, db_engine, owner_id
):
    member_id = _create(http, admin_headers, "ana").json()["id"]
    token = _bearer(http, "ana")
    with Session(db_engine) as s:
        device = s.exec(select(ClientRecord).where(ClientRecord.user_id == member_id)).one()
        tv = ClientRecord(name="Tele", key_hash="h-tv")
        s.add(tv)
        s.commit()
        s.add(ConversationRecord(client_id=device.id, owner_user_id=member_id, agent="main",
                                 session_key="agent:main:fogar-priv", kind="created"))
        s.add(ConversationRecord(client_id=tv.id, agent="main",
                                 session_key="agent:main:fogar-hogar", kind="created"))
        s.commit()
    assert http.delete(f"/home/users/{member_id}", headers=admin_headers).status_code == 204
    assert http.get("/auth/me", headers=token).status_code == 401
    departures._erase_person(member_id)  # pasado el plazo (`test_departures.py`)
    with Session(db_engine) as s:
        assert s.get(UserRecord, member_id) is None
        assert s.exec(select(ClientRecord).where(ClientRecord.user_id == member_id)).all() == []
        keys = [c.session_key for c in s.exec(select(ConversationRecord)).all()]
    assert keys == ["agent:main:fogar-hogar"]  # la del hogar se queda
    assert http.delete(f"/home/users/{member_id}", headers=admin_headers).status_code == 404


# ── Conversaciones vistas por cada usuario (paso 6) ─────────────────────────


def test_each_user_sees_the_home_and_their_own(http, admin_headers, db_engine, owner_id):
    _create(http, admin_headers, "ana")
    sito, ana = _bearer(http, "sito"), _bearer(http, "ana")
    with Session(db_engine) as s:
        tv = ClientRecord(name="Tele", key_hash="h-tv")
        s.add(tv)
        s.commit()
        tv_id = tv.id
    import asyncio

    service = app.state.conversations
    home = asyncio.run(service.create(tv_id, "main"))
    created = http.post("/conversations", json={}, headers=ana)
    assert created.status_code == 201, created.text
    anas = created.json()
    with Session(db_engine) as s:
        ana_id = s.exec(select(UserRecord).where(UserRecord.username == "ana")).one().id
    assert anas["owner_user_id"] == ana_id  # la crea desde su dispositivo: es suya

    def listed(headers):
        rows = http.get("/conversations", headers=headers).json()
        return {r["id"] for r in rows}

    assert listed(ana) == {home.id, anas["id"]}
    assert listed(sito) == {home.id}  # ni el dueño lee lo privado de otro
    assert listed(admin_headers) == {home.id, anas["id"]}  # la máquina, todo
    r = http.get(f"/conversations/{anas['id']}/messages", headers=sito)
    assert r.status_code == 404


# ── Agentes por persona y de lo común (paso 8) ──────────────────────────────


def test_each_person_talks_to_their_agent_and_the_home_to_its_own(
    http, admin_headers, db_engine, owner_id
):
    import asyncio

    _create(http, admin_headers, "ana", agent="openclaw")
    ana = _bearer(http, "ana")
    sito = _bearer(http, "sito")
    created = http.post("/conversations", json={}, headers=ana).json()
    assert created["agent"] == "openclaw"  # el suyo
    assert http.post("/conversations", json={}, headers=sito).json()["agent"] == "main"

    r = http.patch("/home", json={"agent": "A"}, headers=admin_headers)
    assert r.status_code == 200 and r.json() == {"id": "home", "name": "Mi hogar", "agent": "a",
                                           "notify_client_id": None, "timezone": None}
    assert http.post("/conversations", json={}, headers=sito).json()["agent"] == "a"
    with Session(db_engine) as s:
        tv = ClientRecord(name="Tele", key_hash="h-tv")
        s.add(tv)
        s.commit()
        tv_id = tv.id
    conv = asyncio.run(app.state.conversations.default_for(tv_id, "main"))
    assert conv.owner_user_id is None
    from fogar_gateway.services.db_client import db_client

    _, config = asyncio.run(db_client.revalidate("h-tv"))
    assert config.household_agent == "a"  # un dispositivo del hogar, el de lo común


def test_the_list_warns_when_people_share_an_agent(http, admin_headers, owner_id):
    _create(http, admin_headers, "ana")
    _create(http, admin_headers, "pilar", agent="openclaw")
    users = {u["username"]: u for u in http.get("/home/users", headers=admin_headers).json()}
    assert (users["sito"]["effective_agent"], users["sito"]["agent_shared"]) == ("main", True)
    assert (users["ana"]["effective_agent"], users["ana"]["agent_shared"]) == ("main", True)
    assert (users["pilar"]["effective_agent"], users["pilar"]["agent_shared"]) == ("openclaw", False)


def test_home_patch_validates(http, admin_headers):
    assert http.patch("/home", json={"name": None}, headers=admin_headers).status_code == 422
    assert http.patch("/home", json={"x": 1}, headers=admin_headers).status_code == 422
    r = http.patch("/home", json={"name": "Casa", "agent": None}, headers=admin_headers)
    assert r.json() == {"id": "home", "name": "Casa", "agent": None, "notify_client_id": None, "timezone": None}


def test_home_timezone_is_empty_until_chosen_and_validated(http, admin_headers):
    def patch(value):
        return http.patch("/home", json={"timezone": value}, headers=admin_headers)

    assert http.get("/home", headers=admin_headers).json()["timezone"] is None
    assert patch("Europe/Madrid").json()["timezone"] == "Europe/Madrid"
    # Una carpeta, una ruta, otras mayúsculas, vacío: nada cambia.
    for bad in ("Europe", "../etc/passwd", "/etc/localtime", "europe/madrid", "", "CET-1", "x\0"):
        r = patch(bad)
        assert (r.status_code, r.json()["detail"]) == (422, "invalid_timezone"), bad
    assert patch(3).status_code == 422
    assert patch(None).json()["detail"] == "null_not_allowed"
    assert http.get("/home", headers=admin_headers).json()["timezone"] == "Europe/Madrid"


def test_a_new_home_timezone_recomputes_the_reminders(http, admin_headers, db_engine):
    def patch(zone):
        assert http.patch("/home", json={"timezone": zone}, headers=admin_headers).status_code == 200
        with Session(db_engine) as s:
            return s.get_one(AutomationRecord, "a1").next_at

    now = datetime.now(UTC)
    with Session(db_engine) as s:
        s.add(AutomationRecord(
            id="a1", home_id="home", kind="reminder", text="x", local_time="2026-01-01T09:00:00",
            days="mon", next_at=now + timedelta(days=9), request_key="k", created_at=now))
        s.commit()
    assert patch("Asia/Tokyo").hour == 0  # las 9 de Tokio
    assert patch("Etc/UTC").hour == 9


@pytest.mark.parametrize("method, path, body", [
    ("patch", "", {"display_name": "New"}),
    ("put", "/password", {"password": PW + " nueva"}),
])
def test_a_write_to_a_person_deleted_meanwhile_is_404(
    http, admin_headers, db_engine, owner_id, monkeypatch, method, path, body
):
    """#379: the person goes away between the route reading them and writing: 404, no audit row
    and no false audit alarm (not 503 `audit_unavailable`)."""
    from sqlmodel import col, func

    from fogar_gateway.api import home_routes
    from fogar_gateway.db.models import AuditEventRecord
    from fogar_gateway.services import audit

    ana = _create(http, admin_headers, "ana").json()["id"]
    real = home_routes._get

    def read_then_delete(session, user_id, **kw):
        found = real(session, user_id, **kw)
        with Session(db_engine) as other:
            other.delete(other.get(UserRecord, user_id))
            other.commit()
        return found

    def audit_rows():
        with Session(db_engine) as s:
            return s.exec(
                select(func.count()).select_from(AuditEventRecord).where(col(AuditEventRecord.action).like("home.%"))
            ).one()

    monkeypatch.setattr(home_routes, "_get", read_then_delete)
    rows, failed = audit_rows(), audit.counters["failed"]
    r = getattr(http, method)(f"/home/users/{ana}{path}", json=body, headers=admin_headers)
    assert r.status_code == 404, r.text
    assert audit_rows() == rows
    assert audit.counters["failed"] == failed

