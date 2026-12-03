"""Lectura del primer mensaje (handshake) de un WebSocket, compartida por `/ws/stream` y `/ws/ha`."""

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ValidationError

from fogar_gateway.core.config import settings
from fogar_gateway.models.close_codes import Close, send_close
from fogar_gateway.models.schemas import PROTOCOL_VERSION

logger = logging.getLogger(__name__)


async def read_handshake[M: BaseModel](
    websocket: WebSocket,
    model: type[M],
    *,
    reject: Callable[[str], None],
    log_prefix: str = "",
    loads: Callable[[str], Any] = json.loads,
) -> M | None:
    """Lee y valida el handshake con `model`. Devuelve `None` si ya cerró el socket (llamando
    antes a `reject(motivo)`: `too_large`, `protocol`, `invalid`, `timeout`, `not_text`) o si el
    cliente se desconectó (sin cierre ni `reject`). `log_prefix` se antepone a sus logs (qué
    endpoint rechaza). `loads` permite a un test sustituir el
    parseo (p. ej. para simular un RecursionError)."""
    try:
        raw_msg = await asyncio.wait_for(
            websocket.receive_text(), timeout=settings.HANDSHAKE_TIMEOUT_S
        )
        if len(raw_msg) > settings.HANDSHAKE_MAX_BYTES:
            # Antes de parsear/autenticar: json.loads + pydantic cuestan ~8x el tamaño.
            logger.warning(
                f"{log_prefix}Handshake rechazado: {len(raw_msg)} caracteres > HANDSHAKE_MAX_BYTES."
            )
            reject("too_large")
            await send_close(websocket, Close.HANDSHAKE_TOO_LARGE)
            return None
        msg_data = loads(raw_msg)
        # Antes de validar: un cliente de otra versión debe ver 4003, no 4000 por un campo que
        # esa versión no tenía. `type(...) is int`: `true` no es la versión 5.
        if isinstance(msg_data, dict):
            protocol = msg_data.get("protocol")
            if type(protocol) is not int or protocol != PROTOCOL_VERSION:
                # Solo un entero se registra: otro tipo puede traer la credencial o texto del usuario.
                shown = protocol if type(protocol) is int else type(protocol).__name__
                logger.warning(f"{log_prefix}Handshake rechazado: protocol={shown} != {PROTOCOL_VERSION}.")
                reject("protocol")
                await send_close(websocket, Close.PROTOCOL_UNSUPPORTED)
                return None
        return model.model_validate(msg_data)  # JSON que no es objeto → ValidationError (D-r4-1)
    except (ValueError, RecursionError) as e:
        # ValueError cubre JSONDecodeError, ValidationError y el límite de 4300 dígitos de un
        # entero; RecursionError, un anidamiento profundo (D-r5-2).
        # G-27b (#216): str(ValidationError) incluye `input_value=` con el dict entero
        # (el token). Solo campo y tipo de error; de JSONDecodeError, su mensaje
        # (posición, sin el documento); de lo demás, solo el tipo.
        if isinstance(e, ValidationError):
            detail = ", ".join(
                f"{'.'.join(str(p) for p in err['loc'])}:{err['type']}"
                for err in e.errors(include_input=False, include_url=False, include_context=False)
            )
        elif isinstance(e, json.JSONDecodeError):
            detail = f"JSON inválido ({e.msg})"
        else:
            detail = f"JSON inválido ({type(e).__name__})"
        logger.error(f"{log_prefix}Payload inicial inválido de handshake. {detail}")
        reject("invalid")
        await send_close(websocket, Close.HANDSHAKE_INVALID)
        return None
    except TimeoutError:
        logger.warning(f"{log_prefix}Handshake no recibido dentro de HANDSHAKE_TIMEOUT_S.")
        reject("timeout")
        await send_close(websocket, Close.HANDSHAKE_TIMEOUT)
        return None
    except KeyError:
        # #232: starlette's receive_text() lee message["text"]; un primer frame binario
        # (o cualquier mensaje sin "text") lanza KeyError. Sin contenido en el log.
        logger.warning(f"{log_prefix}Handshake rechazado: el primer mensaje no es texto.")
        reject("not_text")
        await send_close(websocket, Close.HANDSHAKE_NOT_TEXT)
        return None
    except WebSocketDisconnect:
        logger.info(f"{log_prefix}Cliente desconectado antes o durante el handshake.")
        return None
