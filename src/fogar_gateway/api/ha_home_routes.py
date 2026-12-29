"""
ha_home_routes.py
~~~~~~~~~~~~~~~~~
`/home/ha` (#462, I2): la copia viva de la casa de Home Assistant, solo lectura, para el panel.
Ver `services/ha/home.py`. Todo pide `home:read` o `home:control` (#464: quien controla la casa
tiene que verla); actuar sobre ella es de `ha_control_routes.py`.

- `GET /home/ha`: estado y recuentos (siempre 200).
- `GET /home/ha/home`: la casa entera; 503 `ha_unavailable` si la copia no está `ready`.
- `GET /home/ha/stream` (SSE): `status`, luego `snapshot` si está lista, y después lo que cambie.
  Dura como mucho `HA_STREAM_MAX_S`; al reconectar con `Last-Event-ID` recibe solo lo perdido si
  sigue en el historial de la copia, y si no, otra foto.
"""

import asyncio
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse

from fogar_gateway.api.deps import (
    Caller,
    Principal,
    caller_of,
    current_principal,
    gate,
    require_any_scope,
)
from fogar_gateway.core.exceptions import ClientInactive, ClientNotFound
from fogar_gateway.core.streaming import ClosingStreamingResponse
from fogar_gateway.services import events as ev
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.ha.policy import actor_kind
from fogar_gateway.services.scopes import HOME_CONTROL, HOME_READ

# Un stream largo: reabrirlo ya no reenvía la casa (se reanuda con `Last-Event-ID`), el apagado no
# lo espera (`core/server_exit` lo corta con `cut_listeners`), un cambio de permisos lo corta al momento
# (`close_client`) y uno de política manda `controls`; el plazo solo acota cuánto vive una autorización
# sin releerse.
HA_STREAM_MAX_S = 600.0

router = APIRouter(
    prefix="/home/ha",
    tags=["home-assistant"],
    dependencies=[
        Depends(require_any_scope(HOME_READ, HOME_CONTROL)),
        gate("ha.home.read"),
    ],
)


@router.get("")
async def get_summary(request: Request) -> dict:
    return request.app.state.ha_home.summary()


def _view(principal: Principal) -> tuple[bool, bool]:
    """`(exposed_only, personal)`. Un aparato con `home:admin` ve toda la casa y el resto, las
    entidades expuestas a Assist; lo personal (dónde está cada persona, su móvil) solo la máquina."""
    kind = actor_kind(principal)
    return kind == "limited", kind == "machine"


@router.get("/home")
async def get_home(request: Request, principal: Principal = Depends(current_principal)) -> dict:
    home = request.app.state.ha_home
    snapshot = home.snapshot(*_view(principal))
    if snapshot is None:
        raise HTTPException(
            status_code=503, detail={"code": "ha_unavailable", "status": home.status}
        )
    return snapshot


def _last_id(value: str | None) -> int | None:
    try:
        return int(value.strip()) if value is not None else None
    except ValueError:
        return None  # basura: foto entera


async def _same_view(principal: Principal, view: tuple[bool, bool]) -> bool:
    """Lo que ve sigue siendo lo que se decidió al autenticar: un cambio de permisos entre esa
    lectura y `listen()` no encontró oyente que cortar (como `_still` de `/events`)."""
    if not isinstance(principal, Caller):
        return True  # la máquina: nada suyo cambia sin reiniciar
    try:
        client, _ = await db_client.revalidate(principal.device.key_hash)
        fresh = await caller_of(client)
    except (ClientNotFound, ClientInactive, ValueError, HTTPException):
        return False
    # El `Client` entero, como `_still`: scopes, permisos del rol (`actions`) y agentes.
    return client == principal.device and _view(fresh) == view


@router.get("/stream")
async def get_stream(
    request: Request,
    principal: Principal = Depends(current_principal),
    last_event_id: str | None = Header(default=None),
) -> StreamingResponse:
    home = request.app.state.ha_home
    exposed_only, personal = _view(principal)
    resume = _last_id(last_event_id)

    async def stream():
        # Sin await entre `listen()` y las lecturas: lo perdido, o la foto con el id de su último
        # evento, enlaza con la cola sin huecos ni repetidos.
        listener = home.listen(
            exposed_only, principal.device.id if isinstance(principal, Caller) else None, personal
        )
        try:
            status = ev.sse({"type": "status", **home.summary()})  # sin id: no es un punto de reanudación
            head = home.replay(listener, resume)
            if head is None:
                snapshot = home.snapshot(exposed_only, personal)
                head = [] if snapshot is None else [(home.last_id, {"type": "snapshot", **snapshot})]
            if not await _same_view(principal, (exposed_only, personal)):
                yield "retry: 1000\n\n"  # reconecta y se autentica con lo de ahora
                return
            yield "retry: 1000\n\n"
            yield status
            for event_id, event in head:
                yield ev.sse(event, event_id)
            deadline = time.monotonic() + HA_STREAM_MAX_S
            while (left := deadline - time.monotonic()) > 0:
                # Lector lento (reconecta y reanuda) o cortado por el gateway: el aparato se
                # retiró, se desactivó o cambió de permisos (reconecta y recibe la foto entera).
                if listener.overflowed or listener.closed:
                    return
                try:
                    event_id, event = await asyncio.wait_for(
                        listener.queue.get(), timeout=min(left, ev.KEEPALIVE_S)
                    )
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                if listener.closed:
                    return
                yield ev.sse(event, event_id)
        finally:
            listener.close()

    return ClosingStreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
