"""
events_routes.py
~~~~~~~~~~~~~~~~
`GET /events` (5.0, #412): el stream SSE de un aparato (`conversations:read`), con todo lo que
pasa en las conversaciones que puede ver. Ver `services/events.py`.

- El primer evento es `ready`. Regla del cliente: espera `ready` antes de su primer `POST`.
- Cada evento lleva un `id:` que siempre sube; reconectar con `Last-Event-ID` reenvía lo perdido
  si sigue en el búfer del aparato y, si no, manda `resync` (el cliente vuelve a pedir el estado
  de lo que tenga abierto: `GET /conversations/{id}`).
- `?audio=1` (5c): los avisos de las conversaciones de las que este aparato es dispositivo de
  avisos suenan aquí (eventos `audio`, sin id: no se reenvían al reanudar).
- Cada stream dura como mucho `STREAM_MAX_S` (`retry: 1000`): el navegador reconecta solo y no
  pierde nada. Cortar la conexión nunca para un turno.
"""

import asyncio
import logging
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from fogar_gateway.api import tools_routes
from fogar_gateway.api.deps import Caller, Principal, current_actor, gate, require_scope
from fogar_gateway.core.exceptions import ClientInactive, ClientNotFound
from fogar_gateway.core.streaming import ClosingStreamingResponse
from fogar_gateway.models.schemas import PROTOCOL_VERSION, Client, ClientConfig
from fogar_gateway.services import events as ev
from fogar_gateway.services.authz import Actor, safe_authorize
from fogar_gateway.services.authz.registry import HOME_DEVICES_PERSONAL_READ
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.presence import EVENTS_GRACE_S, DevicePresence
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import CONVERSATIONS_READ

router = APIRouter()
logger = logging.getLogger(__name__)


async def _touch(client_id: str) -> None:
    """`last_seen_at` del aparato; un fallo de la BD nunca corta el stream."""
    try:
        await db_client.touch(client_id, None)
    except Exception as e:  # noqa: BLE001 — frontera: la hora de la última conexión es cosmética
        logger.warning(f"[{client_id}] /events: last_seen_at sin guardar ({describe_error(e)}).")


def _last_id(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value.strip())
    except ValueError:
        return -1  # basura: no se puede reanudar (resync)


async def _still(key_hash: str, client: Client, config: ClientConfig) -> bool:
    try:
        return await db_client.revalidate(key_hash) == (client, config)
    except (ClientNotFound, ClientInactive, ValueError):  # retirado, o su lista ya no se lee
        return False


@router.get("/events", dependencies=[gate("events.read")])
async def get_events(
    request: Request,
    principal: Principal = Depends(require_scope(CONVERSATIONS_READ)),
    actor: Actor = Depends(current_actor),
    last_event_id: str | None = Header(default=None),
    audio: bool = Query(default=False),
) -> StreamingResponse:
    if not isinstance(principal, Caller):
        # Un stream es de un aparato (sus conversaciones visibles): la máquina no tiene ninguno.
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="device_required")
    try:
        client, config = await db_client.revalidate(principal.device.key_hash)
    except (ClientNotFound, ClientInactive):  # retirado entre medias
        raise HTTPException(status_code=401, detail="not_authenticated") from None
    hub: ev.EventHub = request.app.state.events
    # Los `device_*` de los aparatos personales solo llegan a quien puede leerlos (admin/owner con
    # `home:admin`); decidido una vez por stream, sin fila de auditoría (reconecta cada ~25 s).
    personal_ok = safe_authorize(actor, HOME_DEVICES_PERSONAL_READ).effect == "allow"
    resume = _last_id(last_event_id)
    ready = {"type": "ready", "protocol": PROTOCOL_VERSION, "device_id": client.id}

    async def stream():
        # Dentro del generador: si el cliente se va antes de que empiece, no queda un oyente
        # colgado (su `finally` no correría). Sin await hasta registrarlo: nada se pierde entre
        # la reanudación y la cola.
        device = hub.open(client, config, audio=audio, personal_ok=personal_ok)
        replay = device.replay(resume) if resume is not None else None
        listener = device.listen()
        # #473: un stream abierto cuenta como conexión; al cerrarse, con margen para reconectar.
        presence: DevicePresence | None = getattr(request.app.state, "presence", None)
        fresh = (
            presence.connect(client.id, listener, personal=client.user_id is not None)
            if presence is not None
            else False
        )
        head = ["retry: 1000\n\n"]
        if resume is not None and replay is not None:
            head.append(ev.sse(ready))  # sin id: el cliente ya sabe desde dónde va
            head.extend(replay)
        else:
            now = ev.current_id()
            head.append(ev.sse(ready, now))
            if resume is not None:
                head.append(ev.sse({"type": "resync"}, now))
        try:
            # Un cambio de permisos entre la lectura de arriba y `open` no encontró nada que cortar:
            # se relee ya registrado (a partir de aquí, el corte sí lo encuentra). Reconecta.
            if not await _still(principal.device.key_hash, client, config):
                hub.close_device(client.id)
                yield head[0]
                return
            if fresh:
                # Una racha nueva (no cada reconexión de 25 s): `last_seen_at`, como al abrir
                # /ws/stream o /ws/ha (#473, opción 3).
                await _touch(client.id)
            for line in head:
                yield line
            deadline = time.monotonic() + ev.STREAM_MAX_S
            while (left := deadline - time.monotonic()) > 0:
                try:
                    item = await asyncio.wait_for(
                        listener.queue.get(), timeout=min(left, ev.KEEPALIVE_S)
                    )
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                if item is None:  # cola desbordada o aparato cerrado: reconecta y reanuda
                    return
                yield item[1]
        finally:
            device.unlisten(listener)
            if presence is not None:
                presence.disconnect(client.id, listener, grace=EVENTS_GRACE_S)
            if not device.connected:
                # #480: sin `/events` abierto sus herramientas pasan a la gracia de reconexión.
                tools_routes.mark_disconnected(request.app, client.id)

    return ClosingStreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
