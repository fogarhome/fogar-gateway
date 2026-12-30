"""Eliminar una conversación del todo: su sesión de OpenClaw (`sessions.delete` con `purge`) y su fila.

Un `chat.send` a una clave purgada crea una sesión vacía, así que antes se cierra la clave
(`ConversationIndex.sealed`) y se espera a lo que ya había salido. La fila solo se borra cuando OpenClaw
confirma que no queda nada: hasta entonces guarda `deleting_at` y la conversación sigue cerrada, también
tras un reinicio; termina al volver a conectar con OpenClaw (`resume`) o al repetir el DELETE. Solo se reabre si es seguro que no se borró nada."""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Final

from fogar_gateway.core.config import settings
from fogar_gateway.services.approvals import Approvals
from fogar_gateway.services.channel import ChannelHub
from fogar_gateway.services.conversations import Conversation, ConversationService, TitleCache
from fogar_gateway.services.events import EventHub
from fogar_gateway.services.openclaw.client import (
    ORCHESTRATOR_ERROR,
    ORCHESTRATOR_UNAVAILABLE_ERROR,
    OrchestratorRequestError,
)
from fogar_gateway.services.openclaw.reconnecting import ReconnectingOpenClawClient
from fogar_gateway.services.reconnection import ConnectionState, describe_error

logger = logging.getLogger(__name__)

ADMIN_REQUIRED: Final = "orchestrator_admin_required"
UNCONFIRMED: Final = "conversation_delete_unconfirmed"
AGENT_LEAVING: Final = "agent_leaving"  # se borrará con su agente, o se podrá borrar si lo recuperan
# 73 s vistos con OpenClaw cargado.
PURGE_TIMEOUT_S = 240.0
# Lo que se espera a que OpenClaw responda a lo que ya se le había enviado.
DRAIN_S = 15.0
# OpenClaw recién arrancado acepta la conexión, pero aún responde UNAVAILABLE unos segundos.
RESUME_DELAY_S = 15.0
_READ_TRIES, _READ_AGAIN_S = 3, 0.5
_PURGED: Final = frozenset({"purged", "already-absent"})


class _Failed(Exception):
    """`intact`: seguro que OpenClaw no borró nada."""

    def __init__(self, code: str, *, intact: bool = True) -> None:
        super().__init__(code)
        self.code = code
        self.intact = intact


class ConversationDeletion:
    """La instancia única (`app.state.conversation_deletion`)."""

    def __init__(
        self,
        conversations: ConversationService,
        hub: ChannelHub,
        openclaw: ReconnectingOpenClawClient,
        approvals: Approvals,
        events: EventHub,
        titles: TitleCache,
        *,
        bridges: Callable[[], list[Any]],
        admin: Callable[[], bool],
    ) -> None:
        self._conversations = conversations
        self._hub = hub
        self._openclaw = openclaw
        self._approvals = approvals
        self._events = events
        self._titles = titles
        self._bridges = bridges
        self._admin = admin
        self._running: dict[str, asyncio.Task[str | None]] = {}

    async def delete(
        self, conversation: Conversation, record: Callable[[], Awaitable[None]]
    ) -> str | None:
        """None si ya no existe; si no, un código estable. `record` la apunta en la auditoría, antes
        de borrar nada. Sigue aunque quien la pidió se vaya; pedirla dos veces a la vez es una sola."""
        task = self._running.get(conversation.id)
        if task is None:
            task = asyncio.create_task(self._run(conversation, record), name="conversation-delete")
            self._running[conversation.id] = task
            task.add_done_callback(lambda _: self._running.pop(conversation.id, None))
            self._hub.supervise(task)
        return await asyncio.shield(task)

    async def resume(self) -> None:
        """Termina los que quedaron a medias: una vez por conexión con OpenClaw. Quién lo pidió ya
        está en la auditoría."""

        async def recorded() -> None: ...

        await asyncio.sleep(RESUME_DELAY_S)
        await asyncio.gather(
            *(self.delete(c, recorded) for c in self._conversations.index.unfinished()),
            return_exceptions=True,  # cada una ya deja su fallo en el log
        )

    async def _run(self, c: Conversation, record: Callable[[], Awaitable[None]]) -> str | None:
        index = self._conversations.index
        pending = c.session_key in index.sealed  # un intento anterior quedó sin confirmar
        marked = purging = False
        try:
            if await self._conversations.agent_leaving(c.agent):
                raise _Failed(AGENT_LEAVING)
            await self._session_id(c.session_key)  # OpenClaw responde: aún no se ha tocado nada
            await record()
            # Antes de cerrarla: quien llegue sin pedir ninguna ya recibe otra del día.
            await self._conversations.set_deleting(c, True)
            marked = True
            index.seal(c.session_key)
            await self._drain(c.session_key)
            await self._close(c)
            purging = True
            await self._purge(c.session_key)
            await self._conversations.delete(c)
        except Exception as e:  # decide si se reabre; lo inesperado se relanza
            intact = e.intact if isinstance(e, _Failed) else not purging
            if marked and intact and not pending:
                try:  # antes de reabrirla: si se usara con la marca puesta, `resume` la eliminaría
                    await self._conversations.set_deleting(c, False)
                    index.unseal(c.session_key)
                except Exception as mark:  # noqa: BLE001 — la BD falla: sigue cerrada y `resume` la termina
                    logger.warning("conversation delete: not reopened: id=%s error=%s", c.id, describe_error(mark))
                    if isinstance(e, _Failed):
                        e.code = UNCONFIRMED
            logger.warning(
                "conversation delete failed: id=%s error=%s closed=%s", c.id,
                e.code if isinstance(e, _Failed) else describe_error(e), c.session_key in index.sealed,
            )
            if isinstance(e, _Failed):
                return e.code
            raise
        self._titles.deleted(c.session_key)
        self._events.publish_conversation("conversation_deleted", c)
        logger.info("conversation deleted: id=%s", c.id)
        return None

    async def _drain(self, key: str) -> None:
        """Lo que ya había salido hacia esa sesión termina antes: si no, la crearía después."""

        def busy() -> bool:
            channel = self._hub.get(key)
            return self._openclaw.writing(key) or (channel is not None and channel.awaits_ack)

        try:
            async with asyncio.timeout(DRAIN_S):
                while busy():  # noqa: ASYNC110 — dos sitios sin evento común; dura milisegundos
                    await asyncio.sleep(0.02)
        except TimeoutError:
            raise _Failed(ORCHESTRATOR_UNAVAILABLE_ERROR) from None

    async def _session_id(self, key: str) -> str | None:
        """Su `sessionId`, o None si OpenClaw dice que esa sesión no existe. Lo demás es un fallo."""
        if self._openclaw.state != ConnectionState.CONNECTED:
            raise _Failed(ORCHESTRATOR_UNAVAILABLE_ERROR)
        if not self._admin():
            raise _Failed(ADMIN_REQUIRED)
        for attempt in range(_READ_TRIES):
            if attempt:  # recién creada, su primera lectura puede fallar
                await asyncio.sleep(_READ_AGAIN_S)
            try:
                history = await self._openclaw.request("chat.history", {"sessionKey": key, "limit": 1})
            except OrchestratorRequestError as e:
                if str(e) == ORCHESTRATOR_ERROR:
                    continue
                break
            info = history.get("sessionInfo")
            session_id = history.get("sessionId")
            if isinstance(session_id, str) and session_id:
                return session_id
            if (
                session_id is None and isinstance(info, dict) and info.get("sessionId") is None
                # Sin el campo cuando ese agente ya no existe: que al menos hable de esta sesión.
                and ("sessionId" in info or info.get("key") == key)
            ):
                return None
            break  # una respuesta a medias no dice nada
        raise _Failed(ORCHESTRATOR_UNAVAILABLE_ERROR)

    async def _close(self, c: Conversation) -> None:
        self._approvals.close_conversation(c)
        channel = self._hub.take(c.session_key)
        if channel is not None:
            await channel.close_deleted(settings.SESSION_TEARDOWN_S)
            self._events.forget_channel(channel)
        for result in await asyncio.gather(
            *(bridge.conversation_deleted(c.id) for bridge in self._bridges()), return_exceptions=True
        ):
            if isinstance(result, Exception):
                logger.warning("conversation delete: a session did not leave (%s)", describe_error(result))

    async def _purge(self, key: str) -> None:
        for last in (False, True):
            # Si no existe, un id inventado: OpenClaw responde `already-absent`, o `session-changed` si
            # resulta que sí. Así lo confirma él, no una lectura.
            expected = await self._session_id(key) or str(uuid.uuid4())
            try:
                result = await self._openclaw.request(
                    "sessions.delete",
                    {"key": key, "purge": True, "expectedSessionId": expected}, PURGE_TIMEOUT_S,
                )
            except OrchestratorRequestError as e:
                if e.reason == "session-changed" and not last:
                    continue
                raise _refused(e) from None
            if result.get("purgeStatus") in _PURGED:
                return
            break
        raise _Failed(UNCONFIRMED, intact=False)


def _refused(e: OrchestratorRequestError) -> _Failed:
    if not e.sent:
        return _Failed(ORCHESTRATOR_UNAVAILABLE_ERROR)
    if e.upstream_code == "FORBIDDEN":
        return _Failed(ADMIN_REQUIRED)
    if e.upstream_code == "INVALID_REQUEST":  # sin `purge` (viejo), o la sesión no para de cambiar
        return _Failed(ORCHESTRATOR_ERROR)
    return _Failed(UNCONFIRMED, intact=False)
