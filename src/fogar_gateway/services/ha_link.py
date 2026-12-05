"""El puente de Home Assistant (#457): una conexión viva por gateway.

`/ws/ha` registra aquí su conexión. Una nueva del mismo aparato sustituye a la anterior (la vieja
recibe 4201); la de otro aparato mientras hay un puente vivo se rechaza (`attach` devuelve False).
Solo ids, huellas (`key_fp`) y versiones: nunca la clave ni su hash en logs o en `snapshot()`.
"""

import logging
from dataclasses import dataclass
from datetime import datetime

from fastapi import WebSocket

from fogar_gateway.models.close_codes import Close, send_close
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.stats import gateway_stats

logger = logging.getLogger(__name__)


@dataclass(eq=False)
class HaConnection:
    client_id: str
    client_name: str
    key_fp: str  # huella de la clave (8 hex, `fingerprint_key`): para los logs, nunca la clave ni su hash
    websocket: WebSocket
    connected_at: datetime
    ha_version: str | None
    integration_version: str | None


class HomeAssistantLink:
    def __init__(self) -> None:
        self.current: HaConnection | None = None

    async def attach(self, conn: HaConnection) -> bool:
        """Registra `conn`; si había otra del mismo aparato, la cierra con 4201 antes de quedarse
        con el sitio. False (sin tocar nada) si el puente vivo es de otro aparato: para cambiar de
        instancia de HA hay que revocar el aparato viejo."""
        old = self.current
        if old is not None and old.client_id != conn.client_id:
            gateway_stats.ha_handshake_rejected("bridge_busy")
            logger.warning(
                f"ha_link: Puente rechazado: client_id={conn.client_id} fp={conn.key_fp}; "
                f"ya hay uno vivo de client_id={old.client_id}."
            )
            return False
        # El cambio va antes de cualquier await: entre el mismo aparato gana el último attach y
        # cada conexión desplazada se cierra una sola vez, aunque dos attach se crucen.
        self.current = conn
        if old is not None and old is not conn:
            try:
                await send_close(old.websocket, Close.HA_REPLACED)
            except Exception as e:  # noqa: BLE001 — frontera: el socket viejo puede estar muerto y la nueva conexión debe entrar igual
                logger.debug("ha_link: closing replaced socket failed (%s)", describe_error(e))
            gateway_stats.ha_replaced()
            logger.info(
                f"ha_link: Conexión sustituida: client_id={old.client_id} fp={old.key_fp} "
                f"cede el puente a client_id={conn.client_id} fp={conn.key_fp}."
            )
        return True

    def detach(self, conn: HaConnection) -> None:
        """Quita `conn` solo si sigue siendo la actual (una sustituida no borra a su sucesora)."""
        if self.current is conn:
            self.current = None

    async def revoke(self, client_id: str) -> None:
        """Cierra con 4200 la conexión viva si es de ese aparato."""
        conn = self.current
        if conn is None or conn.client_id != client_id:
            return
        # El sitio se libera antes del await: el HA nuevo que entra mientras el retirado aún cierra
        # no recibe 4201. El `detach`/`bridge_detached` tardío del viejo ya no toca al nuevo (`is current`).
        self.current = None
        try:
            await send_close(conn.websocket, Close.REVOKED)
        except Exception as e:  # noqa: BLE001 — frontera: el socket puede estar ya muerto
            logger.debug("ha_link: closing revoked socket failed (%s)", describe_error(e))

    def snapshot(self) -> dict:
        conn = self.current
        if conn is None:
            return {"connected": False}
        return {
            "connected": True,
            "device": {"id": conn.client_id, "name": conn.client_name},
            "since": conn.connected_at.isoformat(),
            "ha_version": conn.ha_version,
            "integration_version": conn.integration_version,
        }
