# ruff: noqa: F811 — el fixture `world` se importa de test_authz_unknown_reads
"""Las rutas pasan por `authorize` (ADR de autorización): la fila de auditoría de un `manage`
va en la transacción del cambio (sin rastro, no hay cambio), tocar a un dueño es `owner_required`
(403 `owner_only` en el cable), la puerta del canal y los deny dejan fila, y un admin no ve en la
auditoría los ids de las conversaciones privadas ajenas."""

import json
import threading
import time

import pytest
from sqlmodel import Session, select

from fogar_gateway.api import system_routes
from fogar_gateway.db.models import (
    AuditEventRecord,
    ClientRecord,
    ConversationRecord,
    UserRecord,
)
from fogar_gateway.models.schemas import PROTOCOL_VERSION
from fogar_gateway.services import audit
from fogar_gateway.services.reconnection import ConnectionState, ServiceStatus
from tests.integration.conftest import CLIENT_ID
from tests.integration.test_auth import PASSWORD, _add_user
from tests.integration.test_authz_unknown_reads import (  # noqa: F401 — fixtures
    SCOPES_ADMIN,
    _add,
    world,
)


def _rows(db_engine, *actions: str) -> list[AuditEventRecord]:
    with Session(db_engine) as s:
        rows = list(s.exec(select(AuditEventRecord).order_by(AuditEventRecord.id)).all())
    # Sin el apunte de cada uso de la `X-Admin-Token`, que no es lo que se mide aquí.
    rows = [r for r in rows if r.action != "system.admin_token.use"]
    return [r for r in rows if not actions or r.action in actions]


def _text(rows) -> str:
    return " ".join(str(v) for r in rows for v in r.model_dump().values())


def _new_user(client, headers, name="nueva", role="member"):
    r = client.post(
        "/home/users",
        json={"username": name, "display_name": name.title(), "password": PASSWORD, "role": role,
              "allowed_agents": None},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


# --- la fila va en la transacción del cambio ---


def test_a_manage_change_leaves_its_row_with_the_delta_and_no_personal_data(client, world, db_engine):
    owner = world["owner"]
    uid = _new_user(client, owner)
    assert client.patch(
        f"/home/users/{uid}", json={"role": "admin", "is_active": False, "display_name": "Secreto"},
        headers=owner,
    ).status_code == 200
    assert client.delete(f"/home/users/{uid}", headers=owner).status_code == 204
    rows = _rows(db_engine, "home.users.create", "home.users.update", "home.users.delete")
    assert [(r.action, r.effect, r.level, r.resource_type, r.resource_id) for r in rows] == [
        ("home.users.create", "allow", "manage", "person", uid),
        ("home.users.update", "allow", "manage", "person", uid),
        ("home.users.delete", "allow", "manage", "person", uid),
    ]
    assert [json.loads(r.detail) if r.detail else None for r in rows] == [
        {"role": "member", "agents": "*"}, {"active": False, "role": "admin", "was_role": "member"},
        {"was_role": "admin"},
    ]
    # Quién fue: la dueña, por su móvil. Y de la persona, solo su id: nada de nombres ni claves.
    assert {(r.actor_kind, r.role, r.user_id, r.device_id, r.channel) for r in rows} == {
        ("person", "owner", world["owner_id"], "movil-duena", "http")}
    assert all(r.trace_id for r in rows)
    text = _text(rows)
    assert "nueva" not in text.lower() and "Secreto" not in text and PASSWORD not in text


def test_device_changes_leave_the_scope_delta(client, world, db_engine, admin_headers):
    r = client.post("/home/devices", json={"name": "Altavoz", "scopes": ["conversations:read"]},
                    headers=admin_headers)
    did = r.json()["id"]
    assert client.patch(f"/home/devices/{did}", json={"scopes": ["home:read", "conversations:read"],
                                                      "is_active": False}, headers=admin_headers).status_code == 200
    assert client.post(f"/home/devices/{did}/rotate-key", headers=admin_headers).status_code == 200
    assert client.delete(f"/home/devices/{did}", headers=admin_headers).status_code == 204
    rows = _rows(db_engine, "home.devices.create", "home.devices.update", "home.devices.rotate_key",
                 "home.devices.delete")
    assert [r.action for r in rows] == [
        "home.devices.create", "home.devices.update", "home.devices.rotate_key", "home.devices.delete"]
    assert json.loads(rows[0].detail) == {"scopes_added": "conversations:read"}
    assert json.loads(rows[1].detail) == {"active": False, "scopes_added": "home:read"}
    assert all(r.resource_id == did and r.actor_kind == "system" for r in rows)  # la máquina
    assert "client_key" not in _text(rows) and "key" not in " ".join(
        k for r in rows for k in json.loads(r.detail or "{}"))


def _boom(*_a, **_k):
    raise RuntimeError("no hay auditoría")


@pytest.mark.parametrize("case", ["create_user", "update_user", "delete_user", "set_password",
                                  "patch_home", "create_device", "patch_device", "rotate_key",
                                  "delete_device"])
def test_if_the_row_cannot_be_written_the_change_does_not_happen(
    client, world, db_engine, admin_headers, monkeypatch, case
):
    uid = _new_user(client, admin_headers, "otra")
    device = client.post("/home/devices", json={"name": "Aparato"}, headers=admin_headers).json()
    with Session(db_engine) as s:
        before_key = s.get(ClientRecord, device["id"]).key_hash

    real_row = audit._row
    monkeypatch.setattr(audit, "_row", _boom)  # lo que `add_audit` usa: sin fila, sin cambio
    call = {
        "create_user": lambda: client.post("/home/users", json={
            "username": "tercera", "display_name": "T", "password": PASSWORD,
            "allowed_agents": None}, headers=admin_headers),
        "update_user": lambda: client.patch(f"/home/users/{uid}", json={"display_name": "Cambiado"},
                                            headers=admin_headers),
        "delete_user": lambda: client.delete(f"/home/users/{uid}", headers=admin_headers),
        "set_password": lambda: client.put(f"/home/users/{uid}/password", json={"password": "otra larga!!"},
                                           headers=admin_headers),
        "patch_home": lambda: client.patch("/home", json={"name": "Cambiado"}, headers=admin_headers),
        "create_device": lambda: client.post("/home/devices", json={"name": "Nuevo"}, headers=admin_headers),
        "patch_device": lambda: client.patch(f"/home/devices/{device['id']}", json={"name": "Cambiado"},
                                             headers=admin_headers),
        "rotate_key": lambda: client.post(f"/home/devices/{device['id']}/rotate-key", headers=admin_headers),
        "delete_device": lambda: client.delete(f"/home/devices/{device['id']}", headers=admin_headers),
    }[case]
    r = call()
    assert r.status_code == 503 and r.json()["detail"] == {"code": "audit_unavailable"}, r.text
    monkeypatch.setattr(audit, "_row", real_row)  # volver a poder leer el estado

    with Session(db_engine) as s:
        names = {u.username: u for u in s.exec(select(UserRecord)).all()}
        assert "tercera" not in names and names["otra"].display_name == "Otra"
        assert names["otra"].password_hash.startswith("scrypt$")
        assert s.get(UserRecord, uid) is not None  # no se borró
        dev = s.get(ClientRecord, device["id"])
        assert dev.name == "Aparato" and dev.retired_at is None and dev.key_hash == before_key
        assert len([d for d in s.exec(select(ClientRecord)).all() if d.name == "Nuevo"]) == 0
    assert client.get("/home", headers=admin_headers).json()["name"] != "Cambiado"
    assert audit.counters["failed"] >= 1


def test_a_manage_that_changes_nothing_leaves_no_row(client, world, db_engine, admin_headers, mock_registry):
    owner = world["owner"]
    assert client.delete("/home/pairing/no-existe", headers=owner).status_code == 404
    assert client.put("/home/devices/movil-duena/profiles/tv:nada", json={"user_id": None},
                      headers=owner).status_code == 404
    assert client.delete("/home/devices/movil-duena/profiles/tv:nada", headers=owner).status_code == 404
    # Ya conectado: no hay nada que reconectar.
    r = client.post("/system/services/orchestrator/reconnect", headers=admin_headers)
    assert r.status_code == 202 and r.json() == {"accepted": False}
    mock_registry.trigger_reconnect.assert_not_called()
    assert _rows(db_engine, "pairing.cancel", "home.devices.profiles.link",
                 "home.devices.profiles.delete", "system.orchestrator.reconnect") == []


def test_without_audit_a_pairing_code_is_not_opened_nor_the_orchestrator_reconnected(
    client, admin_headers, monkeypatch, mock_registry
):
    mock_registry.status.return_value = ServiceStatus(
        name="openclaw", state=ConnectionState.RECONNECTING, connected_at=None,
        reconnect_attempts=1, last_error=None,
    )
    real_row = audit._row
    monkeypatch.setattr(audit, "_row", _boom)
    assert client.post("/home/pairing", json={}, headers=admin_headers).status_code == 503
    assert client.post("/system/services/orchestrator/reconnect", headers=admin_headers).status_code == 503
    monkeypatch.setattr(audit, "_row", real_row)
    assert client.get("/home/pairing", headers=admin_headers).json() == []  # el código se canceló


# --- quién toca a un dueño ---


def test_an_admin_cannot_touch_an_owner_and_the_deny_keeps_its_fine_reason(client, world, db_engine):
    admin_id = _add_user(db_engine, "otra-admin", "admin")
    admin = _add(db_engine, "movil-otra-admin", SCOPES_ADMIN, admin_id)
    owner_id = world["owner_id"]
    body = {"username": "x", "display_name": "X", "password": PASSWORD, "allowed_agents": None}
    for r in (
        client.patch(f"/home/users/{owner_id}", json={"display_name": "X"}, headers=admin),
        client.put(f"/home/users/{owner_id}/password", json={"password": "una frase larga"}, headers=admin),
        client.delete(f"/home/users/{owner_id}", headers=admin),
        client.post("/home/users", json={**body, "role": "owner"}, headers=admin),
        client.post("/home/devices/movil-duena/rotate-key", headers=admin),
        client.delete("/home/devices/movil-duena", headers=admin),
        client.patch("/home/devices/movil-duena", json={"name": "mío"}, headers=admin),
    ):
        assert r.status_code == 403 and r.json()["detail"] == "owner_only", r.text  # el código de hoy
    denies = [r for r in _rows(db_engine) if r.effect == "deny"]
    assert {r.reason for r in denies} == {"owner_required"}  # el motivo fino, solo en la auditoría
    assert {r.action for r in denies} == {
        "home.users.update", "home.users.password.set", "home.users.delete", "home.users.create",
        "home.devices.rotate_key", "home.devices.delete", "home.devices.update"}
    assert {(r.resource_type, r.resource_id) for r in denies} >= {("person", owner_id), ("device", "movil-duena")}
    # Una admin sí toca a un miembro; y la dueña, a una admin.
    uid = _new_user(client, admin, "miembro-de-otra")
    assert client.patch(f"/home/users/{uid}", json={"display_name": "Ok"}, headers=admin).status_code == 200
    assert client.patch(f"/home/users/{admin_id}", json={"display_name": "Ok"}, headers=world["owner"]).status_code == 200


def test_an_unknown_device_is_denied_manage_with_the_wire_code_of_today(client, world, db_engine):
    r = client.patch("/home/users/x", json={"display_name": "X"}, headers=world["unknown"])
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"
    assert 'scope="home:admin"' in r.headers["www-authenticate"]
    [row] = _rows(db_engine, "home.users.update")
    assert (row.effect, row.reason, row.actor_kind, row.role, row.device_id) == (
        "deny", "insufficient_role", "unknown", "member", "tele")


# --- la puerta del canal y los deny ---


def test_a_missing_channel_scope_leaves_a_deny_row(client, world, db_engine):
    r = client.get("/system/state", headers=world["speaker"])  # solo `conversations:read`
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"
    assert 'scope="home:read"' in r.headers["www-authenticate"]
    [row] = _rows(db_engine)
    assert (row.action, row.effect, row.reason, row.actor_kind, row.device_id) == (
        "scope.home:read", "deny", "missing_scope", "unknown", "altavoz")


def test_a_ws_without_scope_leaves_a_deny_row_and_the_same_close(client, world, db_engine):
    from starlette.websockets import WebSocketDisconnect

    key = _add(db_engine, "sin-hablar", ["conversations:read"])["authorization"].split()[1]
    with pytest.raises(WebSocketDisconnect) as e, client.websocket_connect("/ws/stream") as ws:
        ws.send_json({"protocol": PROTOCOL_VERSION, "token": key, "input_mode": "text",
                      "output_mode": ["text"]})
        ws.receive_text()
    assert e.value.code == 4011
    [row] = _rows(db_engine)
    assert (row.action, row.effect, row.reason, row.channel, row.device_id) == (
        "conversations.stream", "deny", "missing_scope", "ws", "sin-hablar")


def test_say_leaves_a_row_with_the_outcome_and_never_the_text(client, admin_headers, db_engine):
    r = client.post("/home/devices/no-existe/say", json={"text": "texto privado"}, headers=admin_headers)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "device_not_found"
    [row] = _rows(db_engine, "announce.say")
    assert (row.effect, row.level, row.resource_type, row.resource_id, row.outcome) == (
        "allow", "operate", "device", "no-existe", "device_not_found")
    assert "texto privado" not in _text(_rows(db_engine))


# --- emparejamiento ---


def test_pairing_rows_say_who_opened_the_code_and_which_one_was_used(client, world, db_engine):
    opened = client.post("/home/pairing", json={"client_type": "screen"}, headers=world["owner"]).json()
    r = client.post("/pair", json={"code": opened["code"]})
    assert r.status_code == 201
    new_id = r.json()["client_id"]
    open_row, used_row = _rows(db_engine, "pairing.open", "pairing.redeem")
    assert (open_row.effect, open_row.resource_type, open_row.resource_id, open_row.user_id,
            open_row.device_id) == ("allow", "pairing", opened["id"], world["owner_id"], "movil-duena")
    assert (used_row.effect, used_row.actor_kind, used_row.device_id, used_row.resource_id) == (
        "allow", "unknown", new_id, new_id)
    assert json.loads(used_row.detail)["pairing_id"] == opened["id"]  # enlaza con quien lo abrió
    # El código nunca va a la auditoría.
    assert opened["code"] not in _text(_rows(db_engine))
    # Cancelar otro también deja su fila.
    second = client.post("/home/pairing", json={}, headers=world["owner"]).json()
    assert client.delete(f"/home/pairing/{second['id']}", headers=world["owner"]).status_code == 204
    assert [r.action for r in _rows(db_engine, "pairing.cancel")] == ["pairing.cancel"]


def test_without_the_row_a_pairing_does_not_create_the_device(client, world, db_engine, monkeypatch):
    opened = client.post("/home/pairing", json={"client_type": "screen"}, headers=world["owner"]).json()
    with Session(db_engine) as s:
        before = len(s.exec(select(ClientRecord)).all())
    real_row = audit._row
    monkeypatch.setattr(audit, "_row", _boom)
    r = client.post("/pair", json={"code": opened["code"]})
    assert r.status_code == 503 and r.json()["detail"] == {"code": "audit_unavailable"}, r.text
    monkeypatch.setattr(audit, "_row", real_row)
    with Session(db_engine) as s:
        assert len(s.exec(select(ClientRecord)).all()) == before  # ningún aparato sin su fila
    assert client.post("/pair", json={"code": opened["code"]}).status_code == 201  # el código seguía abierto


def test_a_wrong_code_leaves_a_deny_without_the_code(client, world, db_engine):
    assert client.post("/pair", json={"code": "123456"}).status_code == 400
    [row] = _rows(db_engine, "pairing.redeem")
    assert (row.effect, row.reason, row.actor_kind, row.device_id) == (
        "deny", "invalid_credential", "unknown", None)
    assert "123456" not in _text(_rows(db_engine))


def test_burned_codes_leave_one_row_each_without_the_code(client, world, db_engine):
    """#340: failed attempts burning the open codes are visible in the audit, one row per code."""
    a = client.post("/home/pairing", json={}, headers=world["owner"]).json()
    b = client.post("/home/pairing", json={}, headers=world["owner"]).json()
    cancelled = client.post("/home/pairing", json={}, headers=world["owner"]).json()
    assert client.delete(f"/home/pairing/{cancelled['id']}", headers=world["owner"]).status_code == 204
    wrong = f"{(int(a['code']) + 1) % 10**6:06d}"
    if wrong == b["code"]:
        wrong = f"{(int(a['code']) + 2) % 10**6:06d}"
    for _ in range(5):
        assert client.post("/pair", json={"code": wrong}).status_code == 400
    rows = _rows(db_engine, "pairing.burn")
    assert sorted(r.resource_id for r in rows) == sorted([a["id"], b["id"]])
    assert {(r.effect, r.reason, r.resource_type, r.actor_kind, r.device_id) for r in rows} == {
        ("deny", "burned_by_failures", "pairing", "unknown", None)}
    assert {json.loads(r.detail)["origin"] for r in rows} <= {"loopback", "lan", "other", "unattributed"}
    text = _text(_rows(db_engine))
    assert a["code"] not in text and b["code"] not in text and wrong not in text


# --- el 404 de una conversación que no se ve, y su coherencia con `visible_to` ---


def _conversation(db_engine, conv_id: str, owner_user_id: str | None) -> str:
    with Session(db_engine) as s:
        s.add(ConversationRecord(
            id=conv_id, client_id=CLIENT_ID, owner_user_id=owner_user_id, agent="main",
            session_key=f"agent:main:{conv_id}", kind="created",
        ))
        s.commit()
    return conv_id


def test_a_private_conversation_of_someone_else_is_a_404_for_everyone_but_the_machine(
    client, world, db_engine, admin_headers
):
    ana = _add_user(db_engine, "ana-conv", "member")
    mine = _conversation(db_engine, "c-duena", world["owner_id"])
    hers = _conversation(db_engine, "c-ana", ana)
    home = _conversation(db_engine, "c-hogar", None)
    owner = world["owner"]
    assert client.get(f"/conversations/{mine}", headers=owner).status_code != 404
    assert client.get(f"/conversations/{home}", headers=owner).status_code != 404
    for path in (f"/conversations/{hers}", f"/conversations/{hers}/messages", "/conversations/no-existe"):
        r = client.get(path, headers=owner)  # ni siquiera una dueña ve la privada de otra
        assert r.status_code == 404 and r.json()["detail"] == "Conversation not found"
    assert client.get(f"/conversations/{hers}", headers=admin_headers).status_code != 404  # la máquina, todas
    # Visible para el aparato del hogar solo la del hogar.
    assert client.get(f"/conversations/{home}", headers=world["unknown"]).status_code != 404
    assert client.get(f"/conversations/{mine}", headers=world["unknown"]).status_code == 404
    # Quien lo intenta queda en la auditoría (no el que pregunta por un id que no existe).
    denies = [r for r in _rows(db_engine) if r.reason == "not_visible"]
    assert {r.resource_id for r in denies} == {hers, mine}
    assert {r.device_id for r in denies} == {"movil-duena", "tele"}


def test_conversation_visible_to_and_authorize_agree():
    # `Conversation.visible_to` (listados, defensa en profundidad del canal) y `authorize` (las rutas)
    # no pueden divergir: mismas respuestas para todas las combinaciones.
    from itertools import product

    from fogar_gateway.services.authz import ACTIONS, Actor, Resource, authorize
    from fogar_gateway.services.conversations import Conversation

    read = ACTIONS["conversations.read"]
    for home, owner, viewer_home, viewer in product(
        ("home", "otra"), (None, "u1", "u2"), ("home", "otra"), (None, "u1", "u2")
    ):
        conv = Conversation("c", "d", "main", "k", "created", home_id=home, owner_user_id=owner)
        actor = Actor("person" if viewer else "unknown", "member", viewer_home, viewer, "d",
                      frozenset(), "http", "t")
        decision = authorize(actor, read, Resource(
            "conversation", "c", home_id=conv.home_id, owner_user_id=conv.owner_user_id))
        assert (decision.effect == "allow") == conv.visible_to(viewer_home, viewer), (conv, actor)


# --- GET /home/audit: un admin no ve los ids de las conversaciones privadas ajenas ---


def test_the_audit_log_masks_the_private_conversations_of_others(client, world, db_engine, admin_headers):
    ana = _add_user(db_engine, "ana-audit", "member")
    admin_id = _add_user(db_engine, "admin-audit", "admin")
    admin = _add(db_engine, "movil-admin-audit", SCOPES_ADMIN, admin_id)
    own = _conversation(db_engine, "c-admin", admin_id)
    hers = _conversation(db_engine, "c-ana-2", ana)
    home = _conversation(db_engine, "c-hogar-2", None)
    gone = "c-borrada"  # ya no existe: no se puede probar que no fuera privada
    tv_actor = _actor_row(db_engine)
    for conv_id, resource_type in ((own, "conversation"), (hers, "conversation"), (home, None), (gone, None)):
        audit.record_audit(
            tv_actor, _allow(), conversation_id=conv_id, resource_type=resource_type,
            resource_id=conv_id if resource_type else None,
        )

    def seen(headers):
        r = client.get("/home/audit", headers=headers)
        assert r.status_code == 200, r.text
        return {e["conversation_id"] for e in r.json()["events"] if e["action"] == "tools.call.operate"}

    assert seen(admin) == {own, home, None}  # la de Ana y la borrada, enmascaradas
    masked = [e for e in client.get("/home/audit", headers=admin).json()["events"] if e["masked"]]
    assert len(masked) == 2 and all(e["conversation_id"] is None for e in masked)
    assert {e["resource_id"] for e in masked} <= {None}  # tampoco por el `resource_id`
    assert seen(admin_headers) == {own, hers, home, gone}  # la máquina las ve todas
    # Solo `manage`: una persona sin `home:admin`, ni verla.
    assert client.get("/home/audit", headers=world["member"]).status_code == 403
    assert client.get("/home/audit", headers=world["unknown"]).status_code == 403
    # Paginado y acotado.
    page = client.get("/home/audit?limit=2", headers=admin_headers).json()["events"]
    assert len(page) == 2
    older = client.get(f"/home/audit?limit=2&before={page[-1]['id']}", headers=admin_headers).json()["events"]
    assert older and all(e["id"] < page[-1]["id"] for e in older)
    assert client.get("/home/audit?limit=0", headers=admin_headers).status_code == 422


def _actor_row(db_engine):
    from fogar_gateway.services.authz import Actor

    return Actor("person", "member", "home", "u-x", "tv", frozenset(), "agent", "trace-audit")


def _allow():
    from fogar_gateway.services.authz import Decision

    return Decision("allow", None, "operate", "tools.call.operate")


# --- /system/state/stream se corta al cambiar el rol o los scopes ---


def test_the_state_stream_is_cut_when_a_role_or_scopes_change(client, world, db_engine, monkeypatch):
    monkeypatch.setattr(system_routes, "STATE_STREAM_MAX_S", 6.0)  # sin corte, dura esto
    monkeypatch.setattr(system_routes, "STATE_STREAM_INTERVAL_S", 0.2)
    ana = _add_user(db_engine, "ana-stream", "admin")
    _add(db_engine, "movil-ana-stream", SCOPES_ADMIN, ana)
    headers = {"authorization": "Bearer key-movil-ana-stream"}
    result: dict = {}

    def read_stream():
        started = time.monotonic()
        r = client.get("/system/state/stream", headers=headers)
        result.update(lines=r.text.count("data: "), took=time.monotonic() - started)

    thread = threading.Thread(target=read_stream)
    thread.start()
    time.sleep(0.8)  # ya abierto
    assert thread.is_alive() and result == {}
    cut_at = time.monotonic()
    # Bajarla de rol corta el stream (hasta ahora seguía hasta 25 s): al reconectar, con lo de ahora.
    r = client.patch(f"/home/users/{ana}", json={"role": "member"}, headers={"x-admin-token": "test-admin-token"})
    assert r.status_code == 200
    thread.join(timeout=3)
    assert not thread.is_alive(), "el stream sigue abierto tras bajar el rol"
    assert time.monotonic() - cut_at < 2 and result["took"] < 5 and result["lines"] >= 1
    assert system_routes._state_cuts == {}  # sin restos


def test_changing_the_scopes_of_a_device_cuts_its_state_stream_too(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from fogar_gateway.api.home_routes import close_client_events

    cut = asyncio.Event()
    system_routes._state_cuts["tele"].add(cut)
    try:
        close_client_events(SimpleNamespace(state=SimpleNamespace()), "otro")  # no es suyo
        assert not cut.is_set()
        close_client_events(SimpleNamespace(state=SimpleNamespace()), "tele")
        assert cut.is_set()
    finally:
        system_routes._state_cuts.pop("tele", None)


def test_members_keep_their_own_streams_and_the_machine_has_nothing_to_cut(client, admin_headers, monkeypatch):
    monkeypatch.setattr(system_routes, "STATE_STREAM_MAX_S", 0.5)
    monkeypatch.setattr(system_routes, "STATE_STREAM_INTERVAL_S", 0.1)
    r = client.get("/system/state/stream", headers=admin_headers)
    assert r.status_code == 200 and "data: " in r.text
    assert system_routes._state_cuts == {}

