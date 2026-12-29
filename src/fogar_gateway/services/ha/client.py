"""Cliente de la API WebSocket de Home Assistant por el túnel (#462, I2).

Asigna los `id`, espera cada `result` y reparte los `event` de las suscripciones.
Nunca guarda ni propaga el `message` de un error de HA: solo su `code`.

Una suscripción enviada que no llegó a confirmarse (timeout, cancelada, fallida por el
gateway) queda huérfana: HA pudo crearla, así que su resultado tardío y sus eventos se
consumen sin handler y `reset()` también la da de baja. Las respuestas a esas bajas se
consumen en silencio (no cuentan como id desconocido).
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from fogar_gateway.core.config import settings
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.stats import gateway_stats

logger = logging.getLogger(__name__)

Sender = Callable[[dict], Awaitable[None]]

# Un `code` de HA solo se acepta con esta forma; cualquier otro valor es `error`.
_CODE_RE = re.compile(r"[a-z_]{1,64}")


def _error_code(error: object) -> str:
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and _CODE_RE.fullmatch(code) else "error"


class HaError(Exception):
    """Fallo de una petición a HA: `code` de HA, o `timeout` / `closed` del gateway."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class HaClient:
    def __init__(self, send: Sender) -> None:
        self._send = send
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._subs: dict[int, Callable[[dict], None]] = {}
        # Suscripciones enviadas sin confirmar: `reset()` las da de baja.
        self._orphans: set[int] = set()
        # Ids cuyo `result` se consume sin más (las bajas de `reset()`).
        self._fire_and_forget: set[int] = set()
        # Id → lo que se llama en cuanto llega su `result`, antes de cualquier mensaje posterior.
        self._on_result: dict[int, Callable[[], None]] = {}
        self.closed = False

    async def _call(
        self,
        msg: dict,
        handler: Callable[[dict], None] | None = None,
        on_result: Callable[[], None] | None = None,
    ) -> tuple[int, Any]:
        if self.closed:
            raise HaError("closed")
        self._next_id += 1
        n = self._next_id
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[n] = fut
        if handler is not None:
            self._subs[n] = handler
        if on_result is not None:
            self._on_result[n] = on_result
        sent = ok = False
        try:
            # El plazo cubre el envío y la espera: si HA no lee, el `send` (con el cerrojo del
            # túnel cogido) no se cuelga para siempre.
            async with asyncio.timeout(settings.HA_WS_REQUEST_TIMEOUT_S):
                try:
                    await self._send({"type": "ha_ws", "payload": {**msg, "id": n}})
                except Exception as e:  # noqa: BLE001 — the tunnel's send is a boundary: a dead socket is a closed tunnel
                    logger.debug("ha: orden no enviada (%s)", describe_error(e))
                    raise HaError("closed") from None
                sent = True
                result = await fut
            ok = True
        except TimeoutError:
            sent = True  # un envío que no volvió pudo llegar a salir: una suscripción queda huérfana
            gateway_stats.ha_request_timeout()
            raise HaError("timeout") from None
        finally:
            self._pending.pop(n, None)
            self._on_result.pop(n, None)
            # Una suscripción enviada y sin confirmar sigue viva en HA quizá: huérfana. Si HA
            # la rechazó, `handle` ya quitó su handler.
            if not ok and self._subs.pop(n, None) is not None and sent:
                self._orphans.add(n)
            # `fail_all` pudo resolverlo mientras se enviaba: se recoge para que no salga
            # «Future exception was never retrieved».
            if fut.done() and not fut.cancelled():
                fut.exception()
        return n, result

    async def request(self, msg: dict, on_result: Callable[[], None] | None = None) -> Any:
        """`on_result`: se llama al llegar la respuesta, dentro de `handle` (los mensajes de HA llegan en
        orden: lo que venga después es posterior a ella). No debe lanzar."""
        return (await self._call(msg, on_result=on_result))[1]

    async def subscribe(self, event_type: str, handler: Callable[[dict], None]) -> int:
        n, _ = await self._call({"type": "subscribe_events", "event_type": event_type}, handler)
        return n

    def handle(self, payload: dict) -> bool:
        n = payload.get("id")
        if not isinstance(n, int) or isinstance(n, bool):
            return False
        kind = payload.get("type")
        if kind == "result":
            if n in self._fire_and_forget:
                self._fire_and_forget.discard(n)
                return True
            fut = self._pending.get(n)
            if fut is None or fut.done():
                # El resultado tardío de una suscripción huérfana: esperado, sin más.
                return n in self._orphans
            if payload.get("success") is False:
                self._subs.pop(n, None)  # HA no la creó: nada que dar de baja
                fut.set_exception(HaError(_error_code(payload.get("error"))))
            else:
                fut.set_result(payload.get("result"))
                if (cb := self._on_result.pop(n, None)) is not None:
                    cb()
            return True
        if kind == "event":
            if n in self._orphans:
                return True
            handler = self._subs.get(n)
            event = payload.get("event")
            if handler is None or not isinstance(event, dict):
                return False
            handler(event)
            return True
        return False

    def fail_pending(self, code: str) -> None:
        """Falla las peticiones en vuelo; las suscripciones siguen (las da de baja `reset`)."""
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(HaError(code))
        self._pending.clear()

    def fail_all(self, code: str = "closed") -> None:
        self.fail_pending(code)
        self._subs.clear()

    async def reset(self) -> None:
        forgotten = [*self._subs, *sorted(self._orphans)]
        self._orphans.clear()
        self.fail_all("closed")
        for sub in forgotten:
            self._next_id += 1
            self._fire_and_forget.add(self._next_id)
            msg = {"type": "unsubscribe_events", "subscription": sub, "id": self._next_id}
            try:
                # Mismo plazo que `_call`: un `send` que no vuelve (HA no lee) no cuelga el reset ni el
                # cerrojo del túnel; el timeout cae en el `except` y se sigue con la siguiente baja.
                async with asyncio.timeout(settings.HA_WS_REQUEST_TIMEOUT_S):
                    await self._send({"type": "ha_ws", "payload": msg})
            except Exception as e:  # noqa: BLE001 — best-effort cleanup at a boundary; a dead tunnel is already handled
                logger.debug("ha unsubscribe not sent (%s)", describe_error(e))

    def close(self) -> None:
        self.fail_all("closed")
        self.closed = True
