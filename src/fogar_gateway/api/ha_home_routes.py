"""
ha_home_routes.py
~~~~~~~~~~~~~~~~~
`/home/ha` (#462, I2): la copia viva de la casa de Home Assistant, solo lectura, para el panel.
Ver `services/ha/home.py`. Todo pide `home:read` o `home:control` (#464: quien controla la casa
tiene que verla); actuar sobre ella es de `ha_control_routes.py`.

- `GET /home/ha`: estado y recuentos (siempre 200).
- `GET /home/ha/home`: la casa entera; 503 `ha_unavailable` si la copia no está `ready`.
- `GET /home/ha/stream` (SSE): `status`, luego `snapshot` si está lista, y después lo que cambie.
  Dura como mucho `STREAM_MAX_S` (`retry: 1000`: el navegador reconecta y recibe otra foto).
"""

import asyncio
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from fogar_gateway.api.deps import (
    Caller,
    Principal,
    current_principal,
    gate,
    require_any_scope,
)
from fogar_gateway.core.streaming import ClosingStreamingResponse
from fogar_gateway.services import events as ev
from fogar_gateway.services.ha.policy import actor_kind
from fogar_gateway.services.scopes import HOME_CONTROL, HOME_READ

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


def _exposed_only(principal: Principal) -> bool:
    """Solo la máquina y un aparato con `home:admin` ven toda la casa; el resto, las entidades
    expuestas a Assist (las demás, `person.*` y `device_tracker.*` incluidas, son presencia)."""
    return actor_kind(principal) == "limited"


@router.get("/home")
async def get_home(request: Request, principal: Principal = Depends(current_principal)) -> dict:
    home = request.app.state.ha_home
    snapshot = home.snapshot(_exposed_only(principal))
    if snapshot is None:
        raise HTTPException(
            status_code=503, detail={"code": "ha_unavailable", "status": home.status}
        )
    return snapshot


@router.get("/stream")
async def get_stream(
    request: Request, principal: Principal = Depends(current_principal)
) -> StreamingResponse:
    home = request.app.state.ha_home
    exposed_only = _exposed_only(principal)

    async def stream():
        # Oyente registrado antes de leer el estado: nada se pierde entre la foto inicial y la
        # cola. Entre `listen()` y las lecturas hay un `yield`, así que un cambio de ese hueco
        # puede llegar en la foto y otra vez como evento: repetido e inofensivo.
        listener = home.listen(
            exposed_only, principal.device.id if isinstance(principal, Caller) else None
        )
        try:
            yield "retry: 1000\n\n"
            yield ev.sse({"type": "status", **home.summary()})
            snapshot = home.snapshot(exposed_only)
            if snapshot is not None:
                yield ev.sse({"type": "snapshot", **snapshot})
            deadline = time.monotonic() + ev.STREAM_MAX_S
            while (left := deadline - time.monotonic()) > 0:
                # Lector lento (reconecta y recibe otra foto) o cortado por el gateway: el aparato
                # se retiró, se desactivó o cambió de permisos.
                if listener.overflowed or listener.closed:
                    return
                try:
                    event = await asyncio.wait_for(
                        listener.queue.get(), timeout=min(left, ev.KEEPALIVE_S)
                    )
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                if listener.closed:
                    return
                yield ev.sse(event)
        finally:
            listener.close()

    return ClosingStreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
