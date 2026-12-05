"""El estado del orquestador llega a los clientes del WebSocket (`status`, servicio
`orchestrator`): del cambio de estado de OpenClaw, por el cableado del lifespan, a cada sesión."""

import asyncio

import pytest

from fogar_gateway.services.reconnection import ConnectionState
from tests.integration.conftest import VALID_KEY

HANDSHAKE = {"token": VALID_KEY, "protocol": 5, "input_mode": "text", "output_mode": ["text", "status"]}


@pytest.mark.parametrize(
    ("state", "wire"),
    [
        (ConnectionState.RECONNECTING, "reconnecting"),
        (ConnectionState.DEGRADED, "unavailable"),
        (ConnectionState.CONNECTED, "restored"),
    ],
)
def test_orchestrator_state_change_reaches_the_ws_client(client, state, wire):
    on_change = client.app.state.openclaw.on_state_change

    async def change() -> None:
        on_change(state)
        await asyncio.sleep(0.05)  # el aviso va en una tarea

    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json(HANDSHAKE)
        assert ws.receive_json()["type"] == "ready"
        client.portal.call(change)
        msg = next(m for m in iter(ws.receive_json, None) if m["type"] == "status")
    assert msg == {"type": "status", "service": "orchestrator", "state": wire}
