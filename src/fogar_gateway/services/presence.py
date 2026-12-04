"""
presence.py
~~~~~~~~~~~
Qué aparatos están conectados ahora (#473): `app.state.presence`, solo en memoria.

Un aparato está **conectado** mientras tiene alguna conexión viva con el gateway:

- una sesión de `/ws/stream` (desde que se registra, tras el handshake, hasta su `close_all`);
- el puente `/ws/ha` (desde su `ready` hasta que se va o lo sustituyen);
- un stream de `/events` abierto. Cada stream dura `STREAM_MAX_S` y el cliente reconecta solo,
  así que al cerrarse el último se espera `EVENTS_GRACE_S` antes de darlo por desconectado: una
  reconexión dentro de ese margen no corta la racha.

`/speech/dictation` (una toma) y las peticiones HTTP sueltas (`/v1`, `POST …/messages`) no cuentan.

`connected_since` es el principio de la racha: lo que dura una reconexión de `/events` dentro del
margen no la reinicia. Cada cambio (conectado ↔ desconectado) avisa a `on_change`, que la app
conecta a `/events` (`EventHub.publish_home`: solo a quien puede leer `/home/devices`).

Cada conexión se registra con un objeto propio (`handle`) y se compara por identidad, como
`ClientRegistry`: el cierre tardío de una conexión vieja nunca quita a la nueva, y registrar o
quitar dos veces la misma no hace nada.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from fogar_gateway.services.reconnection import describe_error

logger = logging.getLogger(__name__)

# Margen tras cerrarse el último stream de `/events` de un aparato (que reconecta cada ~25 s con
# `retry: 1000`): menos que esto entre dos streams sigue siendo la misma conexión.
EVENTS_GRACE_S = 10.0


class DevicePresence:
    """Las conexiones vivas de cada aparato y desde cuándo está conectado. Todo en el event loop
    (síncrono, O(1)); nada de esto toca la BD."""

    def __init__(self) -> None:
        self._live: dict[str, list[object]] = {}  # client_id -> sus conexiones (identidad)
        self._since: dict[str, datetime] = {}  # client_id -> principio de la racha
        self._leaving: dict[str, asyncio.TimerHandle] = {}  # client_id -> desconexión aplazada
        self._personal: dict[str, bool] = {}  # client_id -> es de una persona (lo dice quien conecta)
        # (client_id, conectado, desde): la app lo conecta a `/events`. Una excepción aquí nunca
        # rompe la conexión que lo provoca.
        self.on_change: Callable[[str, bool, datetime | None], None] | None = None

    def connect(self, client_id: str, handle: object, *, personal: bool = True) -> bool:
        """Registra una conexión. True si el aparato pasa de desconectado a conectado (una racha
        nueva); una conexión dentro del margen de una que se fue no lo es. `personal`: es el aparato
        de una persona (por defecto sí: lo que no se sabe no se enseña a quien no puede ver
        personales, ver `is_personal`)."""
        self._personal[client_id] = personal
        live = self._live.setdefault(client_id, [])
        if any(h is handle for h in live):
            return False
        live.append(handle)
        leaving = self._leaving.pop(client_id, None)
        if leaving is not None:
            leaving.cancel()  # reconectó dentro del margen: sigue la misma racha
            return False
        if client_id in self._since:
            return False  # ya tenía otra conexión viva
        since = datetime.now(UTC)
        self._since[client_id] = since
        self._notify(client_id, True, since)
        return True

    def disconnect(self, client_id: str, handle: object, grace: float = 0.0) -> None:
        """Quita una conexión (idempotente). Si era la última, el aparato se desconecta ya o, con
        `grace`, cuando pase ese margen sin otra."""
        live = self._live.get(client_id)
        if live is None or not any(h is handle for h in live):
            return
        live[:] = [h for h in live if h is not handle]
        if live:
            return
        del self._live[client_id]
        if grace > 0:
            loop = asyncio.get_running_loop()
            previous = self._leaving.pop(client_id, None)
            if previous is not None:
                previous.cancel()
            self._leaving[client_id] = loop.call_later(grace, self._leave, client_id)
            return
        self._leave(client_id)

    def _leave(self, client_id: str) -> None:
        self._leaving.pop(client_id, None)
        if self._live.get(client_id):
            return  # volvió entre medias
        if self._since.pop(client_id, None) is not None:
            self._notify(client_id, False, None)
        self._personal.pop(client_id, None)

    def is_personal(self, client_id: str) -> bool:
        """Si es el aparato de una persona; uno que no se conoce, sí (falla cerrado)."""
        return self._personal.get(client_id, True)

    def connected_since(self, client_id: str) -> datetime | None:
        """Desde cuándo está conectado, o None si no lo está."""
        return self._since.get(client_id)

    def snapshot(self) -> dict[str, datetime]:
        """Los conectados ahora y desde cuándo (una copia)."""
        return dict(self._since)

    def close(self) -> None:
        """Al apagar: sin desconexiones aplazadas pendientes."""
        for handle in self._leaving.values():
            handle.cancel()
        self._leaving.clear()

    def _notify(self, client_id: str, connected: bool, since: datetime | None) -> None:
        callback = self.on_change
        if callback is None:
            return
        try:
            callback(client_id, connected, since)
        except Exception as e:  # noqa: BLE001 — frontera: un aviso roto no rompe la conexión
            logger.warning(f"[{client_id}] Aviso de conexión fallido ({describe_error(e)}).")
