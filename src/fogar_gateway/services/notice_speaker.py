"""La voz de los avisos guardados en los aparatos con sesión de audio en `/ws/stream`.

Un aviso que debe sonar en un aparato (`Automations.to_speak`, que ya decide cuál: uno privado, solo
en uno de su persona) se dice por su sesión con `TurnController.announce`, de uno en uno, y cuenta
como visto cuando ha terminado de sonar o lo cortan a propósito (`cancel`). Si no se pudo decir, se
reintenta: al volver el aparato (`poke` tras su `ready`) y, si sigue conectado, con una espera que
crece. Entre intento e intento se vuelve a leer qué toca, así que lo visto en otro aparato, lo
caducado o lo que ya no puede sonar ahí no se dice.

Por una sesión que declaró `notices` no se dice nada: su aparato enseña el aviso, le pone la voz y lo
marca como visto cuando alguien lo atiende.

El texto es dato personal: nunca en un log.
"""

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Final

from fogar_gateway.services.automations import Automations, Viewer, spoken_text
from fogar_gateway.services.reconnection import ConnectionState, describe_error
from fogar_gateway.services.speech.ports import TextToSpeechProvider
from fogar_gateway.services.teardown import Teardown

if TYPE_CHECKING:
    from fogar_gateway.services.turns import TurnController

logger = logging.getLogger(__name__)

PROBE_S: Final = 5.0
RETRY_S: Final = 30.0
MAX_RETRY_S: Final = 600.0


async def tts_ready(tts: TextToSpeechProvider, probe_s: float) -> bool:
    """El TTS del gateway puede hablar ahora: ni apagado (`TTS_PROVIDER=off`) ni caído.

    Fuera de `CONNECTED` se sondea (`probe`, acotado) en vez de rechazar sin más: los proveedores
    solo salen de `RECONNECTING` al volver a conectar, y en una casa sin otro uso de la voz un aviso
    rechazado por el estado no lo sacaría nunca."""
    if tts.name == "off":
        return False
    if tts.state == ConnectionState.CONNECTED:
        return True
    try:
        return bool(await asyncio.wait_for(tts.probe(), timeout=probe_s))
    except Exception as e:  # noqa: BLE001 — frontera: una sonda que falla es «TTS no disponible»
        logger.info(f"tts: sonda fallida ({describe_error(e)})")
        return False


def _viewer(session: "TurnController") -> Viewer:
    """El aparato, con los agentes que puede usar ahora: `client` guarda los del handshake y la
    revalidación de la sesión solo refresca `allowed_agents`."""
    agents = session.allowed_agents
    return replace(
        Viewer.of(session.client), agents=None if agents is None else frozenset(agents)
    )


class NoticeSpeaker:
    def __init__(
        self,
        automations: Automations,
        tts: Callable[[], TextToSpeechProvider],
        sessions_of: Callable[[str], "Sequence[TurnController]"],
    ) -> None:
        self._automations = automations
        self._tts = tts
        self._sessions_of = sessions_of  # las de /ws/stream de un aparato, la última al final
        self._live: dict[str, tuple[asyncio.Task[None], asyncio.Event]] = {}

    def poke(self, client_id: str) -> None:
        """Puede haber algo que decir en ese aparato: le toca un aviso, o acaba de conectarse."""
        live = self._live.get(client_id)
        if live is not None:
            live[1].set()
            return
        if self._session(client_id) is None:
            return
        wake = asyncio.Event()
        task = asyncio.create_task(self._run(client_id, wake), name="notice-speaker")
        self._live[client_id] = (task, wake)

    async def aclose(self) -> None:
        async with Teardown("voz de los avisos") as td:
            for task, _ in list(self._live.values()):
                await td.cancel(task, "aviso en voz")

    def _session(self, client_id: str) -> "TurnController | None":
        for turns in reversed(self._sessions_of(client_id)):
            if (
                turns.claimed and not turns.closing
                and turns.wants_audio and not turns.handles_notices
            ):
                return turns
        return None

    async def _run(self, client_id: str, wake: asyncio.Event) -> None:
        """Una sola por aparato: dice lo que toca hasta que no queda nada o se va."""
        wait = RETRY_S
        failed: set[str] = set()
        try:
            while True:
                if wake.is_set():  # uno nuevo, o acaba de conectarse: se prueba todo otra vez, ya
                    wake.clear()
                    failed.clear()
                    wait = RETRY_S
                try:
                    done = await self._next(client_id, failed)
                except Exception as e:  # noqa: BLE001 — frontera: tarea de fondo; se reintenta
                    logger.warning("notices: la voz falló (%s)", describe_error(e))
                    done = False
                if done:
                    continue
                if done is None or self._session(client_id) is None:
                    if wake.is_set():
                        continue
                    return
                try:
                    async with asyncio.timeout(wait):
                        await wake.wait()
                except TimeoutError:
                    # shortcut: uno que nunca se puede decir (un texto sin voz) sigue cada 10 min
                    # mientras el aparato siga conectado; un tope de intentos si llega a molestar.
                    wait = min(wait * 2, MAX_RETRY_S)
                    failed.clear()
        finally:
            self._live.pop(client_id, None)

    async def _next(self, client_id: str, failed: set[str]) -> bool | None:
        """Dice el primer aviso pendiente que no haya fallado en esta vuelta (`failed`): True si
        se intentó, False si solo queda esperar para reintentar y None si no hay ninguno."""
        session = self._session(client_id)
        if session is None:
            return False
        pending = await self._automations.to_speak(_viewer(session), client_id)
        if not pending:
            return None
        notice = next((n for n in pending if n.id not in failed), None)
        if notice is None:
            return False
        if not await tts_ready(self._tts(), PROBE_S):
            return False
        # Sin await desde aquí hasta `announce`: la sesión elegida no se cierra entre medias.
        session = self._session(client_id)
        if session is None:
            return False
        heard: asyncio.Future[bool] = asyncio.get_running_loop().create_future()

        def on_done(ok: bool) -> None:
            if not heard.done():  # cancelada al apagar mientras sonaba
                heard.set_result(ok)

        async def still_due() -> bool:
            try:
                due = await self._automations.to_speak(_viewer(session), client_id)
                return notice.id in {n.id for n in due}
            except Exception as e:  # noqa: BLE001 — frontera: sin saberlo no se dice; se reintenta
                logger.warning("notices: no se pudo comprobar (%s)", describe_error(e))
                return False

        if not session.announce(
            spoken_text(notice), on_done=on_done, still_due=still_due, muted_ok=True
        ):
            return False
        ok = await heard
        logger.info("notices: dicho client_id=%s id=%s heard=%s", client_id, notice.id, ok)
        # shortcut: en un aparato que no declara `notices`, decirlo con la sala vacía lo deja visto;
        # se quita cuando todos los declaren.
        if ok and notice.kind == "order":  # se dijo, pero sigue sin ver hasta que lo atiendan
            await self._automations.said(notice.id)
            return True
        if not ok or not await self._automations.mark_seen(
            _viewer(session), notice.id, user_id=session.client.user_id, client_id=client_id
        ):
            failed.add(notice.id)  # que uno que no se puede decir no tape a los demás
        return True
