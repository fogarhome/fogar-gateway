"""El túnel `ha_ws` por `/ws/ha` (#462, I2): el gateway manda órdenes de HA tras el `ready` y la
integración (aquí, el test por el socket) las contesta. Los datos de HA son los de `FakeHa`."""

import json
import logging

import pytest

from fogar_gateway.services.stats import gateway_stats
from tests.fakes.fake_ha import default_data
from tests.integration.test_ws_ha import (
    BRIDGE_SCOPES,
    HA_ID,
    HA_KEY,
    _add,
    _expect_close,
    _hs,
    _open,
    _state,
    _wait_for,
)

# 6 suscripciones + 5 registros + get_states + exposición a Assist.
SYNC_COMMANDS = 13


@pytest.fixture
def ha_device(db_engine):
    _add(db_engine, HA_ID, HA_KEY, "ha", BRIDGE_SCOPES)


def _ha_totals() -> dict:
    return gateway_stats.snapshot()["home_assistant"]


def _reply(payload: dict, data: dict) -> dict:
    return {"id": payload["id"], "type": "result", "success": True, "result": data.get(payload["type"])}


def _serve_sync(ws, split: str | None = None) -> list[dict]:
    """Contesta la sincronización entera; la respuesta a `split`, en dos trozos `ha_ws_part`."""
    data = default_data()
    received = []
    for _ in range(SYNC_COMMANDS):
        msg = ws.receive_json()
        assert msg["type"] == "ha_ws", msg
        payload = msg["payload"]
        received.append(payload)
        reply = {"type": "ha_ws", "payload": _reply(payload, data)}
        if payload["type"] == split:
            text = json.dumps(reply)
            half = len(text) // 2
            ws.send_json({"type": "ha_ws_part", "data": text[:half], "last": False})
            ws.send_json({"type": "ha_ws_part", "data": text[half:], "last": True})
        else:
            ws.send_json(reply)
    return received


def _tunnel(client, admin_headers) -> dict | None:
    return _state(client, admin_headers)["home_assistant"].get("tunnel")


def _tunnel_status(client, admin_headers, status: str):
    return _wait_for(
        lambda: (t := _tunnel(client, admin_headers)) is not None and t["status"] == status and t
    )


def test_opened_triggers_sync_and_state_shows_ready(client, ha_device, admin_headers, caplog):
    caplog.set_level(logging.DEBUG)
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs(ha_version="2026.11.2"))
        assert ws.receive_json()["type"] == "ready"
        # Sin `ha_ws_opened`, el túnel no existe todavía.
        assert _tunnel(client, admin_headers) == {
            "status": "disconnected",
            "synced_at": None,
            "entities": 0,
        }
        ws.send_json({"type": "ha_ws_opened", "ha_version": "2026.11.2"})
        received = _serve_sync(ws)
        assert received[0] == {"id": received[0]["id"], "type": "subscribe_events", "event_type": "state_changed"}
        tunnel = _tunnel_status(client, admin_headers, "ready")
        assert tunnel["entities"] == 4
        assert isinstance(tunnel["synced_at"], str)
        assert set(tunnel) == {"status", "synced_at", "entities"}
        assert client.app.state.ha_home.ha_version == "2026.11.2"
    every = " ".join(r.getMessage() for r in caplog.records)
    assert "secreto" not in every and HA_KEY not in every


def test_parts_over_socket_reassemble(client, ha_device, admin_headers):
    parts = _ha_totals()["parts"]
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "ha_ws_opened", "ha_version": "2026.11.2"})
        _serve_sync(ws, split="get_states")
        assert _tunnel_status(client, admin_headers, "ready")["entities"] == 4
        assert _ha_totals()["parts"] == parts + 2


def test_closed_auth_invalid_in_state(client, ha_device, admin_headers):
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        # HA rechazó al usuario Fogar al primer intento: nunca hubo `ha_ws_opened`.
        ws.send_json({"type": "ha_ws_closed", "reason": "auth_invalid"})
        _tunnel_status(client, admin_headers, "auth_invalid")
        ws.send_json({"type": "ha_ws_opened", "ha_version": "2026.11.2"})
        _serve_sync(ws)
        _tunnel_status(client, admin_headers, "ready")
        # Una razón desconocida cuenta como `unavailable`: túnel caído, no rechazo.
        ws.send_json({"type": "ha_ws_closed", "reason": "boom"})
        tunnel = _tunnel_status(client, admin_headers, "disconnected")
        assert tunnel == {"status": "disconnected", "synced_at": None, "entities": 0}
        assert _state(client, admin_headers)["home_assistant"]["connected"] is True


def test_ha_ws_closed_disabled(client, ha_device, admin_headers):
    """El interruptor de la integración (#464): la copia se borra y queda `disabled`."""
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "ha_ws_opened", "ha_version": "2026.11.2"})
        _serve_sync(ws)
        _tunnel_status(client, admin_headers, "ready")
        ws.send_json({"type": "ha_ws_closed", "reason": "disabled"})
        tunnel = _tunnel_status(client, admin_headers, "disabled")
        assert tunnel == {"status": "disabled", "synced_at": None, "entities": 0}
        assert _state(client, admin_headers)["home_assistant"]["connected"] is True
        # El interruptor vuelve a encenderse.
        ws.send_json({"type": "ha_ws_opened", "ha_version": "2026.11.2"})
        _serve_sync(ws)
        _tunnel_status(client, admin_headers, "ready")


def test_ha_ws_before_open_ignored_counted(client, ha_device, admin_headers):
    before = _ha_totals()["dropped"].get("before_open", 0)
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "ha_ws", "payload": {"id": 1, "type": "result", "success": True}})
        _wait_for(lambda: _ha_totals()["dropped"].get("before_open", 0) == before + 1)
        assert _state(client, admin_headers)["home_assistant"]["connected"] is True
        assert _tunnel(client, admin_headers)["status"] == "disconnected"


def test_disconnect_clears_tunnel(client, ha_device, admin_headers):
    closed = _ha_totals()["tunnels"]["closed"]
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "ha_ws_opened", "ha_version": "2026.11.2"})
        _serve_sync(ws)
        _tunnel_status(client, admin_headers, "ready")
    _wait_for(lambda: _state(client, admin_headers)["home_assistant"] == {"connected": False})
    home = client.app.state.ha_home
    assert home.status == "disconnected"
    assert home.snapshot() is None and home.ha_version is None
    assert _ha_totals()["tunnels"]["closed"] == closed + 1


def test_replaced_bridge_detach_keeps_new_tunnel(client, ha_device, admin_headers, caplog):
    caplog.set_level(logging.INFO, logger="fogar_gateway.api.ha_routes")

    def detached() -> int:
        return sum(
            "Puente de Home Assistant desconectado" in r.getMessage() for r in caplog.records
        )

    ctx1, ws1, ready1 = _open(client)
    assert ready1["type"] == "ready"
    try:
        ws1.send_json({"type": "ha_ws_opened", "ha_version": "1.0"})
        _serve_sync(ws1)
        _tunnel_status(client, admin_headers, "ready")
        with client.websocket_connect("/ws/ha") as ws2:
            ws2.send_json(_hs())
            assert ws2.receive_json()["type"] == "ready"
            assert _expect_close(ws1)[0] == 4201
            ws2.send_json({"type": "ha_ws_opened", "ha_version": "2.0"})
            _serve_sync(ws2)
            _tunnel_status(client, admin_headers, "ready")
            assert client.app.state.ha_home.ha_version == "2.0"
            # Lo que aún llegue del puente sustituido no toca el túnel nuevo.
            stale = _ha_totals()["frames_ignored"].get("stale", 0)
            ws1.send_json({"type": "ha_ws_closed", "reason": "auth_invalid"})
            _wait_for(lambda: _ha_totals()["frames_ignored"].get("stale", 0) == stale + 1)
            # El handler del viejo sigue vivo (acaba de contar ese `stale`): su `finally` aún
            # no ha corrido.
            assert detached() == 0
            ctx1.__exit__(None, None, None)
            ctx1 = None
            # El `finally` del viejo (bridge_detached) tampoco: se espera a que haya corrido.
            _wait_for(lambda: detached() == 1)
            assert _tunnel(client, admin_headers)["status"] == "ready"
            assert client.app.state.ha_home.ha_version == "2.0"
    finally:
        if ctx1 is not None:
            ctx1.__exit__(None, None, None)


def test_garbage_tunnel_frames_never_close(client, ha_device, admin_headers):
    with client.websocket_connect("/ws/ha") as ws:
        ws.send_json(_hs())
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "ha_ws_opened", "ha_version": "2026.11.2"})
        _serve_sync(ws)
        _tunnel_status(client, admin_headers, "ready")
        invalid = _ha_totals()["frames_ignored"].get("invalid", 0)
        ws.send_json({"type": "ha_ws"})
        ws.send_json({"type": "ha_ws", "payload": [1, 2]})
        ws.send_json({"type": "ha_ws_part", "data": 5, "last": True})
        ws.send_json({"type": "ha_ws_part", "data": "{"})
        _wait_for(lambda: _ha_totals()["frames_ignored"].get("invalid", 0) == invalid + 4)
        # Un `type` que no se puede buscar en un conjunto (lista, objeto) es un tipo desconocido.
        unknown = _ha_totals()["frames_ignored"].get("unknown", 0)
        ws.send_json({"type": ["ha_ws"]})
        ws.send_json({"type": {"a": 1}})
        _wait_for(lambda: _ha_totals()["frames_ignored"].get("unknown", 0) == unknown + 2)
        assert _tunnel(client, admin_headers)["status"] == "ready"
        # Una versión rara no rechaza la apertura: queda en None.
        ws.send_json({"type": "ha_ws_opened", "ha_version": "1\nX"})
        _serve_sync(ws)
        _tunnel_status(client, admin_headers, "ready")
        assert client.app.state.ha_home.ha_version is None
        ws.send_json({"type": "ha_ws_opened", "ha_version": 7})
        _serve_sync(ws)
        _tunnel_status(client, admin_headers, "ready")
        assert _state(client, admin_headers)["home_assistant"]["connected"] is True
        # Una `reason` no hashable cuenta como `unavailable` y tampoco cierra el puente.
        ws.send_json({"type": "ha_ws_closed", "reason": ["x"]})
        _tunnel_status(client, admin_headers, "disconnected")
        ws.send_json({"type": "ha_ws_opened", "ha_version": "2026.11.2"})
        _serve_sync(ws)
        _tunnel_status(client, admin_headers, "ready")
        ws.send_json({"type": "ha_ws_closed", "reason": {"a": 1}})
        _tunnel_status(client, admin_headers, "disconnected")
        assert _state(client, admin_headers)["home_assistant"]["connected"] is True
        ws.send_json({"type": "nope"})  # sigue leyendo: el socket no se cerró
        _wait_for(lambda: _ha_totals()["frames_ignored"].get("unknown", 0) == unknown + 3)
