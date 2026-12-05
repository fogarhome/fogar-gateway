"""`WS /ws/ha` (#457): el puente de Home Assistant.

No es una sesión de conversación: ni FogarBridge, ni canal, ni OpenClaw, ni voz. Un aparato del
hogar de tipo `ha` con `homeassistant:bridge` abre el puente; hay uno vivo por gateway
(`services/ha_link.py`: el nuevo del mismo aparato sustituye al viejo, que recibe 4201; el de
otro aparato se rechaza con 4201). Tras el `ready` el keepalive es el ping/pong de uvicorn y no hay cierre por inactividad.

Por el mismo socket va el túnel de la API de Home Assistant (#462, I2): la integración avisa con
`ha_ws_opened`/`ha_ws_closed` y, mientras está abierto, el gateway le manda órdenes de HA
(`ha_ws`, desde `services/ha/home.py`) y ella le contesta con `ha_ws` o en trozos `ha_ws_part`.
Solo el puente vigente (`ha_link.current`) mueve el túnel: lo que llegue de uno sustituido se
ignora (`stale`). Nada del túnel cierra el puente: un mensaje mal formado se ignora con su
contador, igual que el binario, el JSON roto y los tipos desconocidos. La credencial se revalida
contra la BD cada `SESSION_REVALIDATE_INTERVAL_S` (4200 revocada, 4011 sin el scope). OpenClaw
caído no impide el `ready`. En los logs, `client_id` y `fp=`; nunca el token ni el contenido de
un mensaje.
"""

import asyncio
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, WebSocket

from fogar_gateway._version import __version__
from fogar_gateway.api.deps import declares
from fogar_gateway.api.pairing_routes import gateway_name
from fogar_gateway.api.ws_handshake import read_handshake
from fogar_gateway.core.config import settings
from fogar_gateway.core.exceptions import ClientInactive, ClientNotFound
from fogar_gateway.core.logging import fingerprint_key
from fogar_gateway.models.close_codes import Close, send_close
from fogar_gateway.models.schemas import (
    PROTOCOL_VERSION,
    Client,
    HaHandshake,
    ha_version_or_none,
)
from fogar_gateway.services.audit import audit
from fogar_gateway.services.authz import ACTIONS, channel_decision, device_actor
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.ha.home import HomeAssistantHome
from fogar_gateway.services.ha_link import HaConnection, HomeAssistantLink
from fogar_gateway.services.reconnection import describe_error, traceback_no_message
from fogar_gateway.services.scopes import HA_BRIDGE
from fogar_gateway.services.stats import gateway_stats

logger = logging.getLogger(__name__)

router = APIRouter()

# Un `type` que se puede escribir en el log tal cual; otro valor se registra solo por su tipo.
_LOGGABLE_TYPE = re.compile(r"^[a-z_]{1,32}$")
_TUNNEL_TYPES = frozenset({"ha_ws_opened", "ha_ws_closed", "ha_ws", "ha_ws_part"})
_CLOSE_REASONS = frozenset({"auth_invalid", "disabled", "unavailable"})


_BRIDGE = ACTIONS["ha.bridge.connect"]


@router.websocket("/ws/ha", dependencies=[Depends(declares(_BRIDGE))])
async def ha_websocket(websocket: WebSocket) -> None:
    await websocket.accept()
    handshake = await read_handshake(
        websocket, HaHandshake, reject=gateway_stats.ha_handshake_rejected, log_prefix="/ws/ha: "
    )
    if handshake is None:
        return
    fp = f"fp={fingerprint_key(handshake.token)}"
    ha_link: HomeAssistantLink = websocket.scope["app"].state.ha_link
    ha_home: HomeAssistantHome = websocket.scope["app"].state.ha_home

    try:
        client, _config = await db_client.get_session(handshake.token)
    except (ClientNotFound, ClientInactive):
        logger.warning(f"ha: {fp} Handshake rechazado: credencial inválida o aparato inactivo.")
        gateway_stats.ha_handshake_rejected("invalid_key")
        await send_close(websocket, Close.INVALID_CREDENTIAL)
        return
    except Exception as e:  # noqa: BLE001 — frontera: sin montar no hay puente (1011)
        await _setup_failed(websocket, fp, e)
        return
    # El scope va antes del `touch`: un aparato sin permiso que reintenta no escribe en la BD.
    actor = device_actor(client, "ha_bridge", websocket.state.request_id)
    decision = channel_decision(actor, _BRIDGE, HA_BRIDGE)
    if decision.effect != "allow":
        logger.warning(f"ha: client_id={client.id} {fp} Handshake rechazado: sin scope.")
        gateway_stats.ha_handshake_rejected("missing_scope")
        await audit(actor, decision)
        await send_close(websocket, Close.MISSING_SCOPE)
        return
    try:
        await db_client.touch(client.id, None)
    except Exception as e:  # noqa: BLE001 — frontera: sin montar no hay puente (1011)
        await _setup_failed(websocket, fp, e)
        return
    conn = HaConnection(
        client_id=client.id,
        client_name=client.name,
        key_fp=client.key_hash[:8],  # = fingerprint_key(token)
        websocket=websocket,
        connected_at=datetime.now(UTC),
        ha_version=handshake.ha_version,
        integration_version=handshake.integration_version,
    )

    tasks: set[asyncio.Task[None]] = set()
    connected = False
    # Desde `attach` todo va dentro del `try/finally`: una cancelación en cualquier punto
    # posterior deja igualmente `ha_link.current` limpio.
    try:
        try:
            attached = await ha_link.attach(conn)  # el anterior del mismo aparato recibe 4201
        except Exception as e:  # noqa: BLE001 — frontera: sin montar no hay puente (1011)
            ha_link.detach(conn)
            await _setup_failed(websocket, fp, e)
            return
        if not attached:  # hay un puente vivo de otro aparato: el que entra se va
            await send_close(websocket, Close.HA_REPLACED)
            return
        try:
            await websocket.send_json(
                {"type": "ready", "gateway": gateway_name(), "version": __version__, "protocol": PROTOCOL_VERSION}
            )
        except Exception as e:  # noqa: BLE001 — frontera: el cliente se fue antes del `ready`
            logger.info(f"ha: client_id={client.id} {fp} Sin `ready`: {describe_error(e)}")
            return
        connected = True
        presence = getattr(websocket.scope["app"].state, "presence", None)
        if presence is not None:
            # #473: el puente cuenta como conexión del aparato (del hogar: nunca de una persona).
            presence.connect(client.id, conn, personal=False)
        logger.info(
            f"ha: client_id={client.id} {fp} Puente de Home Assistant conectado "
            f"(ha_version={handshake.ha_version}, integration_version={handshake.integration_version})."
        )

        tasks = {
            asyncio.create_task(
                _receive_loop(websocket, conn, ha_link, ha_home), name="ha-receive"
            ),
            asyncio.create_task(_revalidation_loop(websocket, client), name="ha-revalidate"),
        }
        done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            error = task.exception()
            if error is not None:
                logger.error(f"ha: client_id={client.id} Fallo del puente: {describe_error(error)}")
                if "DISCONNECTED" not in websocket.client_state.name:
                    await send_close(websocket, Close.INTERNAL_ERROR)
    finally:
        # Antes de cualquier await: si este handler está cancelado (anyio cancela de nuevo cada
        # await), el puente sale igual de `ha_link` y del log.
        ha_link.detach(conn)
        ha_home.bridge_detached(conn)  # solo si el túnel era de este puente
        presence = getattr(websocket.scope["app"].state, "presence", None)
        if presence is not None:
            presence.disconnect(client.id, conn)  # idempotente: nada si no llegó a conectar
        if connected:
            logger.info(f"ha: client_id={client.id} {fp} Puente de Home Assistant desconectado.")
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)


async def _setup_failed(websocket: WebSocket, fp: str, error: Exception) -> None:
    logger.error(f"ha: {fp} Fallo al montar el puente: {describe_error(error)}")
    logger.debug(f"ha: montaje: {traceback_no_message(error)}")
    await send_close(websocket, Close.SETUP_FAILED)


def _ignored(
    client_id: str, kind: Literal["binary", "invalid", "unknown", "stale"], shown: str = ""
) -> None:
    gateway_stats.ha_frame_ignored(kind)
    logger.debug(f"ha: client_id={client_id} Mensaje ignorado ({kind}{' ' + shown if shown else ''}).")


async def _receive_loop(
    websocket: WebSocket, conn: HaConnection, ha_link: HomeAssistantLink, ha_home: HomeAssistantHome
) -> None:
    """Lee hasta que el cliente se va. Nada de lo que llega cierra el puente: los mensajes del
    túnel van a `ha_home` (solo los del puente vigente) y el resto se ignora con su contador."""
    client_id = conn.client_id
    # Un cerrojo por conexión para lo que el túnel manda por este socket: varias órdenes a HA
    # (y la sincronización) envían a la vez, y no todos los backends de WebSocket admiten dos
    # `send` solapados (uvicorn sans-IO sí; el `websockets` antiguo no).
    send_lock = asyncio.Lock()
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
        text = message.get("text")
        if text is None:
            _ignored(client_id, "binary")
            continue
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            _ignored(client_id, "invalid")
            continue
        if not isinstance(data, dict):
            _ignored(client_id, "invalid")
            continue
        kind = data.get("type")
        if isinstance(kind, str) and kind in _TUNNEL_TYPES:
            if ha_link.current is not conn:
                _ignored(client_id, "stale", f"type={kind}")
            elif not _tunnel(websocket, conn, ha_home, kind, data, send_lock):
                _ignored(client_id, "invalid", f"type={kind}")
            continue
        shown = kind if isinstance(kind, str) and _LOGGABLE_TYPE.match(kind) else type(kind).__name__
        _ignored(client_id, "unknown", f"type={shown}")


def _tunnel(
    websocket: WebSocket,
    conn: HaConnection,
    ha_home: HomeAssistantHome,
    kind: str,
    data: dict,
    send_lock: asyncio.Lock,
) -> bool:
    """Un mensaje del túnel para `ha_home`; False si le falta un campo o tiene otro tipo.
    `send_lock` es el de la conexión: lo comparten los `send` de todas sus aperturas."""
    if kind == "ha_ws_opened":

        async def send(msg: dict[str, Any]) -> None:
            async with send_lock:
                await websocket.send_json(msg)

        ha_home.tunnel_opened(conn, ha_version_or_none(data.get("ha_version")), send)
    elif kind == "ha_ws_closed":
        reason = data.get("reason")
        # Un valor de otro tipo (lista, objeto) no se puede buscar en el conjunto: `unavailable`.
        if not isinstance(reason, str) or reason not in _CLOSE_REASONS:
            reason = "unavailable"
        ha_home.tunnel_closed(conn, reason)
    elif kind == "ha_ws":
        if not isinstance(data.get("payload"), dict):
            return False
        ha_home.on_text(conn, "ha_ws", data)
    else:  # ha_ws_part
        if not isinstance(data.get("data"), str) or not isinstance(data.get("last"), bool):
            return False
        ha_home.on_text(conn, "ha_ws_part", data)
    return True


async def _revalidation_loop(websocket: WebSocket, client: Client) -> None:
    """Como `FogarBridge._session_revalidation_loop`: borrado, desactivado o clave rotada → 4200;
    sin `homeassistant:bridge` (le quitaron el scope o cambió su tipo) → 4011. Otro error es
    transitorio: solo el tipo al log, y se reintenta en el siguiente tick."""
    while True:
        await asyncio.sleep(settings.SESSION_REVALIDATE_INTERVAL_S)
        try:
            current: Client | None = (await db_client.revalidate(client.key_hash))[0]
        except (ClientNotFound, ClientInactive):
            current = None
        except Exception as e:  # noqa: BLE001 — frontera: un fallo transitorio no cierra el puente
            logger.warning(
                f"ha: client_id={client.id} Revalidación fallida ({type(e).__name__}); se reintenta."
            )
            continue
        if current is None or current.id != client.id:
            logger.warning(f"ha: client_id={client.id} Credencial revocada; se cierra el puente.")
            await send_close(websocket, Close.REVOKED)
            return
        actor = device_actor(current, "ha_bridge", websocket.state.request_id)
        decision = channel_decision(actor, _BRIDGE, HA_BRIDGE)
        if decision.effect != "allow":
            logger.warning(f"ha: client_id={client.id} Sin homeassistant:bridge; se cierra el puente.")
            await audit(actor, decision)
            await send_close(websocket, Close.MISSING_SCOPE)
            return
