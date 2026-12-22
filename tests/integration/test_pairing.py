"""Descubrimiento y emparejamiento (#317): /.well-known/fogar-gateway, POST /pair y /home/pairing."""

import json
import logging
import re
import uuid

import pytest
from sqlmodel import Session, select
from starlette.testclient import TestClient

from fogar_gateway.core.config import settings
from fogar_gateway.db.models import ClientRecord
from fogar_gateway.main import app
from fogar_gateway.services import pairing
from fogar_gateway.services.auth import hash_key
from tests.integration.conftest import ADMIN_TOKEN, _configure_app_mocks

ADMIN = {"x-admin-token": ADMIN_TOKEN}
LAN_PEER = ("192.168.1.50", 40000)


@pytest.fixture
def make_client(mock_services, mock_registry, monkeypatch):
    _configure_app_mocks(mock_registry, monkeypatch)
    opened: list[TestClient] = []

    def make(peer=LAN_PEER, headers=None) -> TestClient:
        c = TestClient(app, client=peer, headers=headers or {})
        c.__enter__()
        opened.append(c)
        return c

    yield make
    for c in opened:
        c.__exit__(None, None, None)


@pytest.fixture
def http(make_client) -> TestClient:
    return make_client()


def _open(http: TestClient, **template) -> dict:
    r = http.post("/home/pairing", json=template, headers=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()


def _wrong(code: str) -> str:
    return f"{(int(code) + 1) % 10**6:06d}"


def _rows(db_engine) -> list[ClientRecord]:
    with Session(db_engine) as s:
        return list(s.exec(select(ClientRecord)).all())


# --- /.well-known ---


def test_well_known_shape(http):
    r = http.get("/.well-known/fogar-gateway")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"service", "version", "gateway_id", "instance_id"}
    assert body["service"] == "fogar-gateway"
    assert str(uuid.UUID(body["gateway_id"])) == body["gateway_id"]


def test_well_known_instance_id_stable_per_process(http):
    a = http.get("/.well-known/fogar-gateway").json()["instance_id"]
    b = http.get("/.well-known/fogar-gateway").json()["instance_id"]
    assert a == b and re.fullmatch(r"[0-9a-f]{16}", a)


def test_well_known_does_not_expose_name(http, monkeypatch):
    monkeypatch.setattr(settings, "GATEWAY_NAME", "mi-servidor")
    assert set(http.get("/.well-known/fogar-gateway").json()) == {
        "service", "version", "gateway_id", "instance_id"
    }


def test_well_known_gateway_id_survives_restart(make_client, db_engine):
    """#472: `gateway_id` sale de la BD y no cambia al reiniciar; `instance_id` es del arranque."""
    from fogar_gateway.db.models import GatewayIdentityRecord

    first = make_client()
    a, ia = (first.get("/.well-known/fogar-gateway").json()[k] for k in ("gateway_id", "instance_id"))
    first.__exit__(None, None, None)  # parada del gateway
    b = make_client().get("/.well-known/fogar-gateway").json()["gateway_id"]
    with Session(db_engine) as s:
        (row,) = s.exec(select(GatewayIdentityRecord)).all()
    assert a == b == row.gateway_id


# --- /home/pairing ---


@pytest.mark.parametrize(
    "method,path",
    [("post", "/home/pairing"), ("get", "/home/pairing"), ("get", "/home/pairing/x"),
     ("delete", "/home/pairing/x")],
)
def test_admin_pairing_requires_token(http, method, path):
    kwargs = {"json": {}} if method == "post" else {}
    assert getattr(http, method)(path, headers={"x-admin-token": "wrong"}, **kwargs).status_code == 401


def test_admin_pairing_validates_template_upfront(http):
    r = http.post(
        "/home/pairing", json={"default_agent": "a", "allowed_agents": ["b"]}, headers=ADMIN
    )
    assert r.status_code == 422
    assert http.post("/home/pairing", json={"tts_speed": 0}, headers=ADMIN).status_code == 422
    assert http.post("/home/pairing", json={"client_key": "x" * 40}, headers=ADMIN).status_code == 422


def test_admin_pairing_open_returns_code_once(http):
    item = _open(http, name="tele", client_type="screen")
    assert len(item["code"]) == 6 and item["code"].isdigit()
    assert item["template"] == {"name": "tele", "client_type": "screen"}
    listed = http.get("/home/pairing", headers=ADMIN).json()
    one = http.get(f"/home/pairing/{item['id']}", headers=ADMIN).json()
    assert [p["id"] for p in listed] == [item["id"]]
    assert "code" not in listed[0] and "code" not in one
    assert item["code"] not in json.dumps(listed) + json.dumps(one)


def test_admin_pairing_ignores_legacy_barge_in_fields(http):
    """#406: a template with the old barge-in fields is accepted (201) and they are dropped."""
    item = _open(http, name="tele", barge_in_enabled=False, barge_in_min_chars=9)
    assert item["template"] == {"name": "tele"}


def test_admin_pairing_limit(http):
    for _ in range(pairing.MAX_OPEN):
        _open(http)
    assert http.post("/home/pairing", json={}, headers=ADMIN).status_code == 409


def test_admin_pairing_cancel(http):
    item = _open(http)
    assert http.delete(f"/home/pairing/{item['id']}", headers=ADMIN).status_code == 204
    assert http.get(f"/home/pairing/{item['id']}", headers=ADMIN).json()["state"] == "cancelled"
    assert http.delete(f"/home/pairing/{item['id']}", headers=ADMIN).status_code == 404
    r = http.post("/pair", json={"code": item["code"]})
    assert r.status_code == 400


# --- POST /pair ---


def test_pair_creates_client_with_template(http, db_engine):
    item = _open(
        http, name="tele", client_type="screen", default_agent="j-assistant",
        allowed_agents=["j-assistant"], tts_voice="ef_dora", push_enabled=False,
    )
    r = http.post("/pair", json={"code": item["code"]})
    assert r.status_code == 201, r.text
    body = r.json()
    assert set(body) == {"client_id", "name", "token", "scopes", "gateway"}
    assert body["name"] == "tele"
    assert set(body["gateway"]) == {"name", "version"}
    assert body["gateway"]["name"]  # el nombre solo sale al canjear un código, nunca en el well-known
    [row] = _rows(db_engine)
    assert row.id == body["client_id"] and row.key_hash == hash_key(body["token"])
    assert (row.client_type, row.default_agent, row.tts_voice, row.push_enabled) == (
        "screen", "j-assistant", "ef_dora", False,
    )
    assert json.loads(row.allowed_agents) == ["j-assistant"]


def test_pair_template_wins_over_client_fields(http, db_engine):
    item = _open(http, name="tele", client_type="screen", output_mode=["text"])
    r = http.post(
        "/pair",
        json={"code": item["code"], "name": "otro", "client_type": "app",
              "output_mode": ["audio", "text"]},
    )
    assert r.status_code == 201
    [row] = _rows(db_engine)
    assert (row.name, row.client_type, json.loads(row.output_mode)) == ("tele", "screen", ["text"])


def test_pair_client_fields_fill_gaps(http, db_engine):
    item = _open(http, default_agent="j-assistant")
    r = http.post(
        "/pair",
        json={"code": item["code"], "name": "Tele del salón", "client_type": "screen",
              "output_mode": ["audio", "text", "status"]},
    )
    assert r.status_code == 201
    [row] = _rows(db_engine)
    assert (row.name, row.client_type, row.default_agent) == ("Tele del salón", "screen", "j-assistant")
    assert json.loads(row.output_mode) == ["audio", "text", "status"]


def test_null_template_fields_do_not_override_client(http, db_engine):
    item = _open(http, name=None, client_type=None, output_mode=None, default_agent="j")
    assert item["template"] == {"default_agent": "j"}
    r = http.post("/pair", json={"code": item["code"], "name": "tele", "client_type": "screen"})
    assert r.status_code == 201, r.text
    [row] = _rows(db_engine)
    assert (row.name, row.client_type, row.default_agent) == ("tele", "screen", "j")


def test_pair_without_any_name_gets_one(http, db_engine):
    item = _open(http)
    assert http.post("/pair", json={"code": item["code"], "client_type": "screen"}).status_code == 201
    [row] = _rows(db_engine)
    assert row.name.startswith("screen-")


def test_pair_rejects_invalid_client_fields(http, db_engine):
    item = _open(http)
    r = http.post("/pair", json={"code": item["code"], "client_type": "tostadora"})
    assert r.status_code == 422
    assert _rows(db_engine) == []
    # Un 422 no cuenta como intento: el código sigue sirviendo.
    assert http.post("/pair", json={"code": item["code"]}).status_code == 201


def test_pair_invalid_code_generic_400(http, monkeypatch):
    used = _open(http)
    assert http.post("/pair", json={"code": used["code"]}).status_code == 201
    expired = _open(http)
    item = http.app.state.pairing.get(expired["id"])
    item.deadline = 0  # vencido
    _open(http)  # uno abierto, para que los fallos cuenten
    bodies = [
        http.post("/pair", json={"code": c})
        for c in (used["code"], expired["code"], "12ab", "")
    ]
    assert {r.status_code for r in bodies} == {400}
    assert {r.text for r in bodies} == {'{"detail":"invalid or expired code"}'}


def test_pair_rejected_without_open_codes(http):
    r = http.post("/pair", json={"code": "123456"})
    assert r.status_code == 400


def test_failed_attempts_burn_all_codes(http):
    a, b = _open(http), _open(http)
    for _ in range(pairing.MAX_FAILED):
        assert http.post("/pair", json={"code": _wrong(a["code"])}).status_code == 400
    assert http.get("/home/pairing", headers=ADMIN).json() == []
    assert http.post("/pair", json={"code": b["code"]}).status_code == 400


def test_burned_code_is_visible_to_the_admin_and_told_apart_from_a_cancel(http):
    """#340: the admin polling a code sees it was burned by failed attempts, not cancelled."""
    burned, cancelled = _open(http), _open(http)
    assert http.delete(f"/home/pairing/{cancelled['id']}", headers=ADMIN).status_code == 204
    for _ in range(pairing.MAX_FAILED):
        assert http.post("/pair", json={"code": _wrong(burned["code"])}).status_code == 400
    state = http.get(f"/home/pairing/{burned['id']}", headers=ADMIN).json()
    assert (state["state"], state["burned"]) == ("cancelled", True)
    state = http.get(f"/home/pairing/{cancelled['id']}", headers=ADMIN).json()
    assert (state["state"], state["burned"]) == ("cancelled", False)
    assert http.get(f"/home/pairing/{_open(http)['id']}", headers=ADMIN).json()["burned"] is False


def test_failure_audit_rows_are_written_after_the_response(make_client, monkeypatch):
    """#340: the burning attempt must not answer slower than a plain wrong code (timing oracle on
    the failure counter): every audit row of a failed redeem is written once the response is out."""
    events: list[str] = []
    monkeypatch.setattr(
        "fogar_gateway.api.pairing_routes.audit_sync", lambda *a, **k: events.append("audit")
    )

    async def spy(scope, receive, send):
        async def mark(message):
            if message["type"] == "http.response.body" and not message.get("more_body"):
                events.append("response")
            await send(message)

        await app(scope, receive, mark)

    make_client()  # wires the app mocks; the spy wraps the same app
    with TestClient(spy, client=LAN_PEER) as http:
        a, _b = _open(http), _open(http)
        events.clear()
        for _ in range(pairing.MAX_FAILED):
            assert http.post("/pair", json={"code": _wrong(a["code"])}).status_code == 400
    # Each failure: its response first, then its rows (the last one also has the burn rows).
    per_failure = [events[i:i + 2] for i in range(0, 8, 2)]
    assert all(e == ["response", "audit"] for e in per_failure), events
    assert events[8:] == ["response", "audit", "audit", "audit"], events


def test_create_failure_keeps_code_open(http, monkeypatch, db_engine):
    from fastapi import HTTPException

    item = _open(http)
    calls = []

    def boom(session, body, **_kw):
        calls.append(body)
        raise HTTPException(status_code=409, detail="client_key already exists")

    monkeypatch.setattr("fogar_gateway.api.pairing_routes.create_client_record", boom)
    for _ in range(pairing.MAX_FAILED):
        assert http.post("/pair", json={"code": item["code"]}).status_code == 409
    monkeypatch.undo()
    assert http.get(f"/home/pairing/{item['id']}", headers=ADMIN).json()["state"] == "open"


def test_pairing_state_after_use(http):
    item = _open(http, name="tele")
    client_id = http.post("/pair", json={"code": item["code"]}).json()["client_id"]
    state = http.get(f"/home/pairing/{item['id']}", headers=ADMIN).json()
    assert (state["state"], state["client_id"], state["client_name"]) == ("used", client_id, "tele")


def test_paired_key_authenticates(make_client):
    http = make_client(("203.0.113.5", 54321))  # fuera de la LAN de confianza: exige clave
    item = _open(http)
    key = http.post("/pair", json={"code": item["code"]}).json()["token"]
    assert http.get("/v1/models").status_code == 401
    assert http.get("/v1/models", headers={"authorization": f"Bearer {key}"}).status_code == 200


def test_pair_logs_never_contain_code_or_key(http, caplog):
    caplog.set_level(logging.DEBUG)
    item = _open(http)
    http.post("/pair", json={"code": _wrong(item["code"])})
    key = http.post("/pair", json={"code": item["code"]}).json()["token"]
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "Emparejamiento: cliente" in text
    assert item["code"] not in text and key not in text
    assert _wrong(item["code"]) not in text


def test_pair_invalid_code_log_keeps_peer_behind_tunnel_header(make_client, caplog):
    """Revisión D-r2-1: una cabecera de túnel no borra la IP del peer del WARNING de /pair."""
    http = make_client(("203.0.113.5", 54321))
    item = _open(http)
    caplog.set_level(logging.WARNING)
    http.post("/pair", json={"code": _wrong(item["code"])}, headers={"cf-connecting-ip": "1.2.3.4"})
    assert any("peer=203.0.113.5" in r.getMessage() for r in caplog.records)


def test_pair_oversized_body_is_413_and_not_counted(http):
    """Auditoría 3.0, D-3: el tope corta antes de la ruta; no quema los códigos abiertos."""
    item = _open(http)
    big = {"code": "1" * (1024 * 1024)}
    for _ in range(pairing.MAX_FAILED + 1):
        assert http.post("/pair", json=big).status_code == 413
    assert http.post("/pair", json={"code": item["code"]}).status_code == 201


def test_screen_pairing_offers_tools_provide(http):
    screen = http.post("/pair", json={"code": _open(http, client_type="screen")["code"]}).json()
    assert "tools:provide" in screen["scopes"]
    other = http.post("/pair", json={"code": _open(http, client_type="app")["code"]}).json()
    assert "tools:provide" not in other["scopes"]
    explicit = _open(http, client_type="screen", scopes=["conversations:read"])
    assert http.post("/pair", json={"code": explicit["code"]}).json()["scopes"] == ["conversations:read"]
