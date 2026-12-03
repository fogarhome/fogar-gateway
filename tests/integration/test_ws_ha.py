"""WS /ws/ha (#457): el puente de Home Assistant. No es una sesión de conversación: sin
FogarBridge, canal, OpenClaw ni voz; una sola conexión viva por gateway."""

import json
import logging
import time

import pytest
from sqlmodel import Session, select
from starlette.websockets import WebSocketDisconnect

from fogar_gateway._version import __version__
from fogar_gateway.api.pairing_routes import gateway_name
from fogar_gateway.core.config import settings
from fogar_gateway.db.models import ClientRecord
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.reconnection import ConnectionState, ServiceStatus
from fogar_gateway.services.stats import gateway_stats

HA_ID = "ha_casa"
HA_KEY = "fgr_ha-bridge-key-0123456789"
HA_NOSCOPE_ID = "ha_sin_puente"
HA_NOSCOPE_KEY = "fgr_ha-noscope-key-0123456789"
SCREEN_ID = "tele_salon"
SCREEN_KEY = "fgr_screen-key-0123456789"
BRIDGE_SCOPES = ["conversations:read", "conversations:write", "home:read", "homeassistant:bridge"]


def _add(db_engine, client_id: str, key: str, client_type: str, scopes: list[str]) -> None:
    with Session(db_engine) as s:
        s.add(
            ClientRecord(
                id=client_id,
                name=client_id.replace("_", " ").title(),
                key_hash=hash_key(key),
                is_active=True,
                client_type=client_type,
                scopes=json.dumps(scopes),
            )
        )
        s.commit()


@pytest.fixture
def ha_devices(db_engine):
    _add(db_engine, HA_ID, HA_KEY, "ha", BRIDGE_SCOPES)
    _add(db_engine, HA_NOSCOPE_ID, HA_NOSCOPE_KEY, "ha", ["conversations:write"])
    # Guardado con el scope del puente, pero su tipo no lo admite: el tope lo quita.
    _add(db_engine, SCREEN_ID, SCREEN_KEY, "screen", BRIDGE_SCOPES)


def _hs(token: str = HA_KEY, **extra) -> dict:
    return {"protocol": 5, "token": token, **extra}


def _state(client, admin_headers) -> dict:
    r = client.get("/system/state", headers=admin_headers)
    assert r.status_code == 200
    return r.json()


def _wait_for(predicate, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError("condición no alcanzada a tiempo")
        time.sleep(0.02)


def _expect_close(ws) -> tuple[int, str]:
    with pytest.raises(WebSocketDisconnect) as exc:
        while True:
            ws.receive_text()
    return exc.value.code, exc.value.reason


def _open(client, **extra):
    """Abre el puente y lee el `ready`; devuelve (contexto, ws, ready)."""
    ctx = client.websocket_connect("/ws/ha")
    ws = ctx.__enter__()
    ws.send_json(_hs(**extra))
    return ctx, ws, ws.receive_json()


# --- feliz ---


def test_ready_and_state_show_the_bridge(client, ha_devices, admin_headers, caplog):
    caplog.set_level(logging.DEBUG)
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs(ha_version="2026.11.2", integration_version="0.3.0", future="x"))
        assert ws.receive_json() == {
            "type": "ready",
            "gateway": gateway_name(),
            "version": __version__,
            "protocol": 5,
        }
        ha = _state(client, admin_headers)["home_assistant"]
        assert ha["connected"] is True
        assert ha["device"]["id"] == HA_ID
        assert ha["ha_version"] == "2026.11.2"
        assert ha["integration_version"] == "0.3.0"
    _wait_for(lambda: _state(client, admin_headers)["home_assistant"] == {"connected": False})
    logged = [r.getMessage() for r in caplog.records]
    assert not any(HA_KEY in m for m in logged)
    assert any("fp=" in m and HA_ID in m for m in logged)


def test_unsafe_versions_become_null(client, ha_devices, admin_headers):
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs(ha_version="1\nX", integration_version="\x1b[31m"))
        assert ws.receive_json()["type"] == "ready"
        ha = _state(client, admin_headers)["home_assistant"]
        assert ha["connected"] is True
        assert ha["ha_version"] is None and ha["integration_version"] is None


@pytest.mark.parametrize("value", ["x" * 40, "x" * 33, 2026.11, 7, ["1"], {"v": 1}])
def test_long_or_non_string_versions_become_null_without_rejecting(client, ha_devices, admin_headers, value):
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs(ha_version=value, integration_version=value))
        assert ws.receive_json()["type"] == "ready"
        ha = _state(client, admin_headers)["home_assistant"]
        assert ha["connected"] is True
        assert ha["ha_version"] is None and ha["integration_version"] is None


def test_rejection_logs_name_the_endpoint(client, ha_devices, caplog):
    caplog.set_level(logging.INFO)
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json({"protocol": 1, "token": "x"})
        _expect_close(ws)
    assert any("/ws/ha: Handshake rechazado" in r.getMessage() for r in caplog.records)


def test_ready_even_with_openclaw_down(client, ha_devices, mock_orchestrator):
    mock_orchestrator.ping.return_value = False
    mock_orchestrator.status.return_value = ServiceStatus(
        name="openclaw",
        state=ConnectionState.RECONNECTING,
        connected_at=None,
        reconnect_attempts=3,
        last_error="ConnectionRefusedError",
    )
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"


# --- rechazos del handshake ---


@pytest.mark.parametrize(
    ("payload", "code", "reason"),
    [
        (json.dumps(_hs(protocol=4)), 4003, "protocol"),
        (json.dumps(_hs(token="fgr_mala")), 4010, "invalid_key"),
        (json.dumps(_hs(token=HA_NOSCOPE_KEY)), 4011, "missing_scope"),
        (json.dumps(_hs(token=SCREEN_KEY)), 4011, "missing_scope"),
        ("{", 4000, "invalid"),
    ],
)
def test_handshake_rejections(client, ha_devices, payload, code, reason):
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_text(payload)
        assert _expect_close(ws)[0] == code
    assert gateway_stats.snapshot()["home_assistant"]["handshake_rejected"] == {reason: 1}


def test_handshake_too_large(client, ha_devices, monkeypatch):
    monkeypatch.setattr(settings, "HANDSHAKE_MAX_BYTES", 64)
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_text(json.dumps(_hs(pad="x" * 100)))
        assert _expect_close(ws)[0] == 4002


def test_handshake_timeout(client, ha_devices, monkeypatch):
    monkeypatch.setattr(settings, "HANDSHAKE_TIMEOUT_S", 0.1)
    with client.websocket_connect("/ws/ha") as ws:
        assert _expect_close(ws) == (4900, "handshake timeout")


def test_setup_failure_closes_1011(client, ha_devices, monkeypatch):
    async def boom(*_a, **_kw):
        raise RuntimeError("db exploded")

    monkeypatch.setattr("fogar_gateway.services.db_client.db_client.touch", boom)
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert _expect_close(ws) == (1011, "session setup failed")


# --- tras el ready ---


def test_garbage_frames_are_ignored_and_counted(client, ha_devices, admin_headers):
    """Review Focus 5: ni binario, ni JSON roto, ni un tipo desconocido cierran el puente."""
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(b"\x00\x01")
        ws.send_text("{")
        ws.send_json({"type": "nope"})
        expected = {"binary": 1, "invalid": 1, "unknown": 1}
        state = _wait_for(
            lambda: (s := _state(client, admin_headers))["totals"]["home_assistant"][
                "frames_ignored"
            ]
            == expected
            and s
        )
        assert state["home_assistant"]["connected"] is True


def test_second_connection_replaces_the_first(client, ha_devices, admin_headers):
    ctx1, ws1, ready1 = _open(client, ha_version="1.0")
    assert ready1["type"] == "ready"
    try:
        with client.websocket_connect("/ws/ha") as ws2:
            ws2.send_json(_hs(ha_version="2.0"))
            assert ws2.receive_json()["type"] == "ready"
            assert _expect_close(ws1) == (4201, "ha bridge replaced or already taken")
            ha = _state(client, admin_headers)["home_assistant"]
            assert ha["connected"] is True and ha["ha_version"] == "2.0"
            assert gateway_stats.snapshot()["home_assistant"]["replaced"] == 1
    finally:
        ctx1.__exit__(None, None, None)


def test_another_device_is_refused_while_a_bridge_lives(client, ha_devices, db_engine, admin_headers, caplog):
    caplog.set_level(logging.WARNING)
    _add(db_engine, "ha_otra", "fgr_ha-otra-key-0123456789", "ha", BRIDGE_SCOPES)
    ctx1, ws1, ready1 = _open(client, ha_version="1.0")
    assert ready1["type"] == "ready"
    try:
        with client.websocket_connect("/ws/ha") as ws2:
            ws2.send_json(_hs(token="fgr_ha-otra-key-0123456789"))
            assert _expect_close(ws2)[0] == 4201
        ha = _state(client, admin_headers)["home_assistant"]
        assert ha["connected"] is True and ha["device"]["id"] == HA_ID
        assert gateway_stats.snapshot()["home_assistant"]["handshake_rejected"] == {"bridge_busy": 1}
        assert not any("fgr_ha" in r.getMessage() for r in caplog.records)
    finally:
        ctx1.__exit__(None, None, None)


def test_missing_scope_does_not_touch_the_db(client, ha_devices, monkeypatch):
    touched = []

    async def spy(*args, **_kw):
        touched.append(args)

    monkeypatch.setattr("fogar_gateway.services.db_client.db_client.touch", spy)
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs(token=HA_NOSCOPE_KEY))
        assert _expect_close(ws)[0] == 4011
    assert touched == []


@pytest.mark.parametrize("how", ["delete", "rotate"])
def test_revoking_the_device_closes_4200_at_once(client, ha_devices, admin_headers, how):
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        if how == "delete":
            assert client.delete(f"/home/devices/{HA_ID}", headers=admin_headers).status_code == 204
        else:
            r = client.post(f"/home/devices/{HA_ID}/rotate-key", headers=admin_headers)
            assert r.status_code == 200
        assert _expect_close(ws) == (4200, "credential revoked")
    _wait_for(lambda: _state(client, admin_headers)["home_assistant"] == {"connected": False})


def test_revalidation_out_of_band_deactivation_closes_4200(client, ha_devices, db_engine, monkeypatch):
    monkeypatch.setattr(settings, "SESSION_REVALIDATE_INTERVAL_S", 0.1)
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        with Session(db_engine) as s:
            rec = s.get(ClientRecord, HA_ID)
            rec.is_active = False
            s.add(rec)
            s.commit()
        assert _expect_close(ws) == (4200, "credential revoked")


def test_revalidation_type_change_drops_the_scope_4011(client, ha_devices, admin_headers, monkeypatch):
    """Review Focus 3: pasar el aparato a `screen` le quita el puente en la siguiente revalidación."""
    monkeypatch.setattr(settings, "SESSION_REVALIDATE_INTERVAL_S", 0.1)
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        r = client.patch(f"/home/devices/{HA_ID}", json={"client_type": "screen"}, headers=admin_headers)
        assert r.status_code == 200
        assert _expect_close(ws) == (4011, "missing scope")
    _wait_for(lambda: _state(client, admin_headers)["home_assistant"] == {"connected": False})


def test_transient_revalidation_error_keeps_the_bridge(client, ha_devices, admin_headers, monkeypatch, caplog):
    monkeypatch.setattr(settings, "SESSION_REVALIDATE_INTERVAL_S", 0.05)
    calls = []

    async def flaky(_key_hash):
        calls.append(None)
        raise OSError("database is locked")

    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        monkeypatch.setattr("fogar_gateway.services.db_client.db_client.revalidate", flaky)
        _wait_for(lambda: len(calls) >= 3)
        assert _state(client, admin_headers)["home_assistant"]["connected"] is True
    assert not any("database is locked" in r.getMessage() for r in caplog.records)


# --- emparejar un `ha` nuevo sustituye al anterior ---


def _pair(client, admin_headers, client_type: str, **fields) -> dict:
    template = {"client_type": client_type, **fields}
    code = client.post("/home/pairing", json=template, headers=admin_headers).json()["code"]
    r = client.post("/pair", json={"code": code})
    assert r.status_code == 201, r.text
    return r.json()


def _retired(db_engine) -> dict[str, bool]:
    with Session(db_engine) as s:
        return {r.id: r.retired_at is not None for r in s.exec(select(ClientRecord)).all()}


def test_pairing_a_new_ha_retires_the_old_one_and_closes_its_bridge(client, ha_devices, db_engine, admin_headers):
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        new = _pair(client, admin_headers, "ha", scopes=BRIDGE_SCOPES)
        assert _expect_close(ws) == (4200, "credential revoked")
    retired = _retired(db_engine)
    assert retired[HA_ID] and not retired[new["client_id"]]
    assert not retired[HA_NOSCOPE_ID]  # un `ha` sin puente (token del agente /v1 de la 5.1) se queda
    assert not retired[SCREEN_ID]  # solo `ha`
    with client.websocket_connect("/ws/ha") as ws:  # el nuevo entra, sin 4201
        ws.send_json(_hs(token=new["token"]))
        assert ws.receive_json()["type"] == "ready"


def test_pairing_another_type_leaves_the_ha_alone(client, ha_devices, db_engine, admin_headers):
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        _pair(client, admin_headers, "screen")
        assert _state(client, admin_headers)["home_assistant"]["connected"] is True
    assert not _retired(db_engine)[HA_ID]


def test_a_code_without_type_redeemed_as_ha_does_not_retire_the_ha(client, ha_devices, db_engine, admin_headers):
    """Quien canjea un código que el administrador abrió sin tipo no puede echar al HA ofreciendo `ha`."""
    code = client.post("/home/pairing", json={}, headers=admin_headers).json()["code"]
    r = client.post("/pair", json={"code": code, "client_type": "ha"})
    assert r.status_code == 201, r.text
    assert not _retired(db_engine)[HA_ID]


def test_pairing_the_first_ha_retires_nothing(client, db_engine, admin_headers):
    _add(db_engine, SCREEN_ID, SCREEN_KEY, "screen", ["conversations:write"])
    _pair(client, admin_headers, "ha", scopes=BRIDGE_SCOPES)
    assert not any(_retired(db_engine).values())
