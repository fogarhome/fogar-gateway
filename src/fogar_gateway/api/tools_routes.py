"""
tools_routes.py
~~~~~~~~~~~~~~~
Las herramientas que un aparato ofrece al agente (#480).

- `PUT /tools/catalog` (`tools:provide`, solo un aparato): el catálogo y los perfiles del
  aparato. 422 `invalid_body` (no es un objeto JSON), 422 `invalid_catalog` (+ `field`, `error`), 409 `events_not_open` (sin `/events`
  abierto nadie recibiría las llamadas), 200 `{"warnings": [...]}`.
- `POST /tools/calls/{call_id}` (`tools:provide`, solo un aparato): su resultado. 204, o 404
  `call_not_found`.
- `GET /home/tools/calls` (`home:admin`): el registro, sin argumentos ni resultados.

Los perfiles personales viven en `/home/devices/{id}/profiles` (`home_routes.py`).
Ni argumentos, ni resultados, ni etiquetas de perfil llegan a un log.
"""

import asyncio
import logging
import time
from asyncio import sleep as _sleep
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response, status

from fogar_gateway.api.deps import Caller, Principal, current_actor, gate, require_scope
from fogar_gateway.core.exceptions import ClientInactive, ClientNotFound
from fogar_gateway.services.authz import Actor
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import TOOLS_PROVIDE
from fogar_gateway.services.tools import store
from fogar_gateway.services.tools.calls import ToolCalls
from fogar_gateway.services.tools.catalog import (
    HOUSEHOLD_FAMILIES,
    RESERVED_FAMILIES,
    TOOL_NAME,
    CatalogInvalid,
    ToolCatalog,
    parse_catalog,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["tools"])

CALLS_LIMIT_DEFAULT = 50
CALLS_LIMIT_MAX = 200
CALLS_PRUNE_EVERY_S = 86_400
# Un nombre que un aparato declaró puede llegar a `status` y `doctor`: solo con forma de herramienta.


def tool_catalog(app: FastAPI) -> ToolCatalog | None:
    return getattr(app.state, "tool_catalog", None)


def tool_calls(app: FastAPI) -> ToolCalls | None:
    return getattr(app.state, "tool_calls", None)


def known_families(app: FastAPI) -> Mapping[str, frozenset[str]]:
    """Las familias y herramientas que el plugin conoce; sin él, ninguna."""
    provider: Callable[[], Mapping[str, frozenset[str]]] | None = getattr(
        app.state, "tools_known", None
    )
    return provider() if provider is not None else {}


def _note_unknown(app: FastAPI, body: dict[str, Any], known: Mapping[str, frozenset[str]]) -> None:
    """Las herramientas que el aparato declara y el plugin no conoce, para `status` y `doctor`."""
    link = getattr(app.state, "tool_link", None)
    names, raw = known.get(str(body.get("family"))), body.get("tools")
    if link is None or names is None or not isinstance(raw, list):
        return
    link.note_unknown(
        n for t in raw
        if isinstance(t, dict) and isinstance(n := t.get("name"), str)
        and TOOL_NAME.fullmatch(n) and n not in names
    )


def mark_disconnected(app: FastAPI, client_id: str) -> None:
    """Su `/events` se cerró del todo: sus herramientas entran en la gracia de reconexión."""
    catalog = tool_catalog(app)
    if catalog is not None:
        catalog.disconnected(client_id, time.monotonic())


def drop_device(app: FastAPI, client_id: str) -> None:
    """Retirado, desactivado o con otra clave: ya no ofrece nada, sin gracia."""
    catalog = tool_catalog(app)
    if catalog is not None:
        catalog.drop(client_id)


def release_device(app: FastAPI, client_id: str) -> None:
    """Retirado: también suelta sus familias del hogar y sus herramientas desactivadas (en la BD
    ya lo hizo `retire_client`)."""
    catalog = tool_catalog(app)
    if catalog is not None:
        catalog.release(client_id)


def events_open(app: FastAPI, client_id: str) -> bool:
    events = getattr(app.state, "events", None)
    device = events.device(client_id) if events is not None else None
    return device is not None and device.connected


def _error(status_code: int, code: str, **extra: object) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, **extra})


def _device_only(principal: Principal) -> Caller:
    if not isinstance(principal, Caller):
        raise _error(status.HTTP_403_FORBIDDEN, "device_required")
    return principal


async def _json_object(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        raise _error(422, "invalid_body") from None
    if not isinstance(body, dict):
        raise _error(422, "invalid_body")
    return body


@router.put("/tools/catalog", dependencies=[gate("tools.catalog.put")])
async def put_catalog(
    request: Request, principal: Principal = Depends(require_scope(TOOLS_PROVIDE))
) -> dict[str, list[str]]:
    caller = _device_only(principal)
    try:
        client, _ = await db_client.revalidate(caller.device.key_hash)
    except (ClientNotFound, ClientInactive):  # retirado o desactivado entre medias
        raise HTTPException(status_code=401, detail="not_authenticated") from None
    body = await _json_object(request)
    known = known_families(request.app)
    registry = tool_catalog(request.app)
    # A family the gateway serves itself is never a device's (`reserved` → 422 `invalid_catalog`).
    reserved = registry.reserved_families() if registry is not None else RESERVED_FAMILIES
    try:
        catalog = parse_catalog(body, known, reserved)
    except CatalogInvalid as e:
        if e.error == "unknown_tool":
            _note_unknown(request.app, body, known)
        raise _error(422, "invalid_catalog", field=e.field, error=e.error) from None
    if registry is None:
        raise _error(503, "tools_unavailable")
    if not events_open(request.app, client.id):
        raise _error(409, "events_not_open")
    # Una familia que no puede ofrecer no crea perfiles; `put` la rechaza con su aviso (la decide
    # otra vez: entre medias hubo un await).
    if (
        catalog.family in HOUSEHOLD_FAMILIES and registry.owner_of(catalog.family) is None
        and registry.refusal(client, catalog.family, time.monotonic()) is None
    ):
        # El primero que declara una familia del hogar que nunca tuvo dueño se la queda (una
        # vacante ya la rechazó `refusal`), y queda guardado: tras reiniciar sigue siendo suya.
        stored, owner = await asyncio.to_thread(
            store.claim_family, client.home_id, catalog.family, client.id
        )
        if stored:  # sin fila: lo retiraron o desactivaron entre medias y `put` lo rechaza
            registry.note_owner(catalog.family, owner)
    if registry.refusal(client, catalog.family, time.monotonic()) is None:
        # Sus herramientas son las suyas de hoy: `client` lleva sus scopes efectivos de ahora.
        await asyncio.to_thread(store.sync_profiles, client.id, catalog.profiles, datetime.now(UTC))
        # Otra vez, sin await hasta `put`: si su `/events` se cerró durante el await, su
        # `mark_disconnected` no encontró entrada y esta quedaría en línea para siempre.
        if not events_open(request.app, client.id):
            raise _error(409, "events_not_open")
    return {"warnings": registry.put(client, catalog, time.monotonic())}


@router.post(
    "/tools/calls/{call_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[gate("tools.result.post")],
)
async def post_call_result(
    call_id: str, request: Request, principal: Principal = Depends(require_scope(TOOLS_PROVIDE))
) -> Response:
    caller = _device_only(principal)
    body = await _json_object(request)
    calls = tool_calls(request.app)
    if calls is None or not calls.resolve(caller.device.id, call_id, body):
        raise _error(404, "call_not_found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/home/tools/calls", dependencies=[gate("tools.calls.read")])
def list_calls(
    before: int | None = Query(default=None, ge=0),
    limit: int = Query(default=CALLS_LIMIT_DEFAULT, ge=1, le=CALLS_LIMIT_MAX),
    actor: Actor = Depends(current_actor),
) -> list[dict[str, Any]]:
    return store.list_calls(actor, before, limit)


async def prune_calls_loop() -> None:
    """La poda del registro de llamadas: una al arrancar y otra cada `CALLS_PRUNE_EVERY_S`. La
    arranca el lifespan y la cancela su `Teardown`."""
    while True:
        try:
            removed = await asyncio.to_thread(store.prune, datetime.now(UTC))
        except Exception as e:  # noqa: BLE001 — frontera: tarea de fondo; un fallo de la poda no para el gateway y se reintenta en la siguiente
            logger.warning("tools: la poda del registro de llamadas falló (%s)", describe_error(e))
        else:
            if removed:
                logger.info("tools: registro de llamadas podado n=%d", removed)
        await _sleep(CALLS_PRUNE_EVERY_S)
