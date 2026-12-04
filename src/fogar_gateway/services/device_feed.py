"""
device_feed.py
~~~~~~~~~~~~~~
Los eventos de aparatos por `/events` (#473): alta, cambio, retirada, conexión y desconexión.

Solo llegan a quien puede leer `/home/devices` (`EventHub.publish_home`: `home:read` efectivo; los
de un aparato personal, solo a quien puede leer los personales) y llevan lo mismo que esa lista (el
aparato tal cual lo da `GET /home/devices/{id}`), nunca su clave. Van con id y en el búfer del aparato, como el resto de `/events`; tras un `resync`, el
cliente vuelve a pedir `GET /home/devices`.

| Evento | Cuándo | Campos |
|---|---|---|
| `device_added` | alta (panel/CLI, emparejamiento, inicio de sesión) | `device_id`, `device` |
| `device_updated` | `PATCH /home/devices/{id}` (nombre, tipo, activo, scopes…) | `device_id`, `device` |
| `device_removed` | retirado (panel/CLI, la persona lo retira o cierra sesión, se borra a su persona) | `device_id` |
| `device_connected` | pasa a tener alguna conexión viva (`services/presence.py`) | `device_id`, `connected_since` |
| `device_disconnected` | ya no le queda ninguna | `device_id` |
"""

from datetime import datetime
from typing import Any, Literal

from fastapi import FastAPI
from pydantic import TypeAdapter

from fogar_gateway.models.admin_schemas import ClientResponse
from fogar_gateway.services.authz import ACTIONS
from fogar_gateway.services.authz.declare import publishes
from fogar_gateway.services.authz.registry import HOME_DEVICES_PERSONAL_READ

_DATETIME = TypeAdapter(datetime)


def with_presence(view: ClientResponse, since: datetime | None) -> ClientResponse:
    """La vista del aparato con `connected` y `connected_since` de ahora."""
    view.connected = since is not None
    view.connected_since = since
    return view


def presence_event(client_id: str, connected: bool, since: datetime | None) -> dict[str, Any]:
    if connected and since is not None:
        return {
            "type": "device_connected",
            "device_id": client_id,
            # Como en `GET /home/devices` (ISO 8601 de pydantic).
            "connected_since": _DATETIME.dump_python(since, mode="json"),
        }
    return {"type": "device_disconnected", "device_id": client_id}


def device_event(
    kind: Literal["device_added", "device_updated"], view: ClientResponse
) -> dict[str, Any]:
    return {"type": kind, "device_id": view.id, "device": view.model_dump(mode="json")}


def removed_event(client_id: str) -> dict[str, Any]:
    return {"type": "device_removed", "device_id": client_id}


@publishes(ACTIONS["home.devices.read"], HOME_DEVICES_PERSONAL_READ)
def publish(app: FastAPI, data: dict[str, Any], personal: bool) -> None:
    """A los `/events` que pueden leer `/home/devices`; si el aparato es `personal` (de una persona),
    solo a los que pueden leer los personales. En el event loop (desde una ruta síncrona, con
    `anyio.from_thread.run_sync`)."""
    events = getattr(app.state, "events", None)
    if events is not None:
        events.publish_home(data, personal=personal)


def presence_of(app: FastAPI, client_id: str) -> datetime | None:
    presence = getattr(app.state, "presence", None)
    return presence.connected_since(client_id) if presence is not None else None


def presence_snapshot(app: FastAPI) -> dict[str, datetime]:
    presence = getattr(app.state, "presence", None)
    return presence.snapshot() if presence is not None else {}
