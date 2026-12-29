"""Los encargos programados al agente: lanza sus ejecuciones y avisa de cómo acaban (vault: JGW Spec
2026-12-26 - Encargos programados al agente).

El reloj de `services/automations.py` deja una ejecución `pending` a su hora; `Orders` la lanza como un
mensaje más de su dueño en el chat del encargo (`send_exclusive`, con el aparato que lo creó), así que el
agente tiene los permisos de esa persona HOY: se vuelven a mirar antes de cada una y, si ya no valen, el
encargo se pausa y avisa.

- **Nunca se repite lo que pudo empezar.** `running` se guarda antes de enviar; lo que siga así al
  arrancar, o se corte sin saber, es `unconfirmed`.
- **Esperar permiso** lo asegura el gateway, no el agente (al que se le caduca un permiso, sigue): poco
  antes de que caduque se corta el turno, y OpenClaw lo da por denegado sin ejecutar nada. «Continuar»
  es otro mensaje, y el agente vuelve a pedirlo: ninguna autorización se guarda.
- Un encargo no crea ni cancela automatismos mientras corre (`Automations.busy_chats`).

Los textos y el resultado son datos personales: nunca en un log ni en `audit_events`.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from typing import Final, Protocol

from sqlmodel import Session, col, select

from fogar_gateway.core.agent_policy import agent_permitted
from fogar_gateway.db.database import get_engine, write_lock
from fogar_gateway.db.models import (
    AutomationRecord,
    AutomationRunRecord,
    ClientRecord,
    NoticeRecord,
)
from fogar_gateway.models.schemas import Client, ClientConfig
from fogar_gateway.services import automations as store
from fogar_gateway.services.approvals import Approval
from fogar_gateway.services.automations import AutomationError, AutomationRow, Automations, Viewer
from fogar_gateway.services.channel import (
    ChannelEvent,
    ChannelHub,
    ChannelToken,
    ChannelToolCall,
    ExclusiveOutcome,
)
from fogar_gateway.services.conversations import Conversation, ConversationService, note_turn_safely
from fogar_gateway.services.db_client import ClientInactive, ClientNotFound
from fogar_gateway.services.personal_agents import foreign_and_waiting, not_ready
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import CONVERSATIONS_WRITE
from fogar_gateway.services.teardown import Teardown
from fogar_gateway.services.text import clean_display

logger = logging.getLogger(__name__)

MAX_PARALLEL: Final = 2  # ejecuciones a la vez, de toda la casa
RUN_MAX_S: Final = 900.0  # lo que puede tardar una, sin contar lo que espera a un permiso
WAIT_MAX: Final = timedelta(hours=24)  # cuánto espera a que alguien le dé permiso
CUT_BEFORE_S: Final = 5.0  # cuánto antes de que caduque un permiso se corta el turno
TICK_S: Final = 1.0  # con una en marcha: cada cuánto se miran sus permisos y su tiempo
POLL_S: Final = 15.0  # lo pendiente que no pudo lanzarse (OpenClaw caído) y las esperas que vencen
SPOKEN_MAX: Final = 500  # como un recordatorio: una lectura larga taparía un temporizador
NO_NEWS: Final = "Sin novedades."
# Con estos no se sabe si OpenClaw llegó a hacerlo.
_UNSURE: Final = frozenset({"orchestrator_disconnected", "turn_timeout", "turn_absorbed", "internal_error"})


class _Approvals(Protocol):
    def pending_for(self, conversation_id: str) -> list[Approval]: ...


class NotAllowed(Exception):
    """La persona, el aparato o el agente ya no valen: `code` es el motivo de la pausa."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class AgentNotReady(Exception):
    """El agente propio de la persona aún no está listo: suele ser pasajero."""


@dataclass(frozen=True)
class _Job:
    """Lo que hace falta para lanzar una ejecución, leído de una vez."""

    run_id: str
    automation_id: str
    owner_user_id: str
    agent: str
    name: str
    text: str
    options: dict[str, str]
    key_hash: str | None
    chat_id: str | None
    resumed: bool


class _Answer:
    """La respuesta final: lo que el agente escribe después de su última herramienta."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self._last = ""

    def __call__(self, event: ChannelEvent) -> None:
        if isinstance(event, ChannelToken):
            self._parts.append(event.text)
        elif isinstance(event, ChannelToolCall):
            self._last, self._parts = self.text, []

    @property
    def text(self) -> str:
        return "".join(self._parts).strip() or self._last


def prompt(job: _Job) -> str:
    """El mensaje que recibe el agente. Queda en el chat, así que se escribe para que lo lea también la
    persona."""
    if job.resumed:
        return (
            f"Continúa con el encargo «{job.name}»: se quedó esperando un permiso y ahora estoy aquí. "
            "Vuelve a pedirlo y termina lo que faltaba, sin repetir lo que ya hiciste."
        )
    lines = [f"Encargo programado: {job.name}", "", job.text, ""]
    lines.append("Hazlo ahora y acaba con el resultado, breve. No hay nadie delante para responder preguntas.")
    if job.options["permission"] == "skip":
        lines.append("Si algo necesita permiso y no llega, sáltatelo, termina el resto y di qué no hiciste.")
    if job.options["notify"] == "news":
        lines.append(f"Si no hay nada nuevo que contar, responde solo: {NO_NEWS}")
    return "\n".join(lines)


class Orders:
    """La instancia única (`app.state.orders`). Sus métodos, desde el event loop."""

    def __init__(
        self,
        automations: Automations,
        hub: ChannelHub,
        conversations: ConversationService,
        approvals: _Approvals,
        *,
        revalidate: Callable[[str], Awaitable[tuple[Client, ClientConfig]]],
        connected: Callable[[], bool],
        tools_sent: Callable[[], Awaitable[None]],
        now_ms: Callable[[], int] = lambda: int(time.time() * 1000),
    ) -> None:
        self._automations = automations
        self._hub = hub
        self._conversations = conversations
        self._approvals = approvals
        self._revalidate = revalidate
        self._connected = connected
        self._tools_sent = tools_sent  # el plugin ya sabe que ese chat tiene herramientas
        self._now_ms = now_ms
        self._wake = asyncio.Event()
        self._live: dict[str, tuple[str, asyncio.Task[None]]] = {}  # ejecución → (encargo, tarea)
        automations.on_order = self._wake.set
        automations.on_cancelled = self._cancelled

    # -- lo que pide una persona ------------------------------------------------------------

    async def run_now(self, viewer: Viewer, automation_id: str, client_id: str) -> AutomationRow:
        """Lo lanza ya, aparte de su horario. `AutomationError`: `automation_not_found`,
        `order_running` o `runs_limit`."""

        def write(session: Session, record: AutomationRecord) -> None:
            now = store._now()
            if store.live_run(session, record.id) is not None:
                raise AutomationError("order_running")
            if store.runs_today(session, record, now) >= store.MAX_RUNS_DAY:
                raise AutomationError("runs_limit")
            session.add(AutomationRunRecord(
                automation_id=record.id, client_id=client_id, due_at=now, created_at=now,
                deadline_at=record.next_at if record.next_at > now else now + store.ONCE_WAITS,
            ))

        row = await self._automations.edit_order(viewer, automation_id, client_id, write)
        self._wake.set()
        return row

    async def resume(self, viewer: Viewer, automation_id: str, client_id: str) -> AutomationRow:
        """«Continuar» la que espera permiso, en nombre del aparato de quien lo pulsa. `AutomationError`:
        `automation_not_found` u `order_not_waiting`."""
        seen: list[str] = []

        def write(session: Session, record: AutomationRecord) -> None:
            run = store.live_run(session, record.id)
            if run is None or run.status != "waiting":
                raise AutomationError("order_not_waiting")
            run.status, run.resumed, run.client_id = "pending", True, client_id
            for notice in session.exec(select(NoticeRecord).where(
                NoticeRecord.run_id == run.id, col(NoticeRecord.seen_at).is_(None)
            )).all():
                notice.seen_at, notice.seen_by_client_id = store._now(), client_id
                notice.seen_by_user_id = record.owner_user_id
                seen.append(notice.id)

        row = await self._automations.edit_order(
            viewer, automation_id, client_id, write, any_status=True, notices=seen
        )
        self._wake.set()
        return row

    def _cancelled(self, automation_id: str) -> None:
        for owner, task in self._live.values():
            if owner == automation_id:
                task.cancel()

    # -- la tarea ---------------------------------------------------------------------------

    async def run(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self._sweep()
            except Exception as e:  # noqa: BLE001 — frontera: tarea de fondo; se reintenta
                logger.warning("orders: vuelta fallida (%s)", describe_error(e))
            try:
                async with asyncio.timeout(POLL_S):
                    await self._wake.wait()
            except TimeoutError:
                pass

    async def aclose(self) -> None:
        """Lo que esté en marcha se corta y se queda `running`: al arrancar será `unconfirmed`."""
        async with Teardown("encargos") as td:
            for _, task in list(self._live.values()):
                await td.cancel(task, "encargo en marcha")

    async def _sweep(self) -> None:
        now = store._now()
        # Empezada y sin nadie que la lleve: la dejó un reinicio, o no se pudo guardar cómo acabó.
        for run_id in await asyncio.to_thread(_ids, "running"):
            if run_id not in self._live:
                await self._end(run_id, "unconfirmed", "interrupted")
        for status, error in (("pending", "not_started"), ("waiting", "permission_timeout")):
            for run_id in await asyncio.to_thread(_ids, status, now):
                if run_id not in self._live:
                    await self._end(run_id, "failed", error, was=status)
        if not self._connected():
            return
        for run_id in await asyncio.to_thread(_ids, "pending"):
            if len(self._live) >= MAX_PARALLEL:
                return  # la que acabe despierta esta tarea
            if run_id not in self._live:
                job = await asyncio.to_thread(_job, run_id)
                # Con su agente sin preparar sigue pendiente, y sin quitarle el sitio a los demás.
                if job is None or await asyncio.to_thread(_agent_waiting, job.owner_user_id, job.agent):
                    continue
                task = asyncio.create_task(self._launch(job), name="order-run")
                self._live[run_id] = (job.automation_id, task)
                task.add_done_callback(partial(self._finished, run_id))

    def _finished(self, run_id: str, task: "asyncio.Task[None]") -> None:
        if not task.cancelled() and (e := task.exception()) is not None:
            logger.warning("orders: no se guardó cómo acabó id=%s (%s)", run_id, describe_error(e))
        self._live.pop(run_id, None)
        self._wake.set()

    async def _launch(self, job: _Job) -> None:
        sent = False
        try:
            try:
                client = await self._allowed(job)
            except AgentNotReady:
                return  # sigue pendiente
            except NotAllowed as e:
                await self._end(job.run_id, "failed", e.code, was="pending", pause=e.code)
                return
            chat = await self._chat(job, client)
            if chat.id != job.chat_id:
                job = replace(job, resumed=False)  # eliminaron el chat que continuaba: empieza entero
            await self._offer_tools(chat)
            started = await asyncio.to_thread(_start, job, chat.id)
            if started is None:
                return  # cancelado o en pausa mientras tanto
            await self._automations.deliver(started)
            sent = True
            await self._turn(job, client, chat)
        except Exception as e:  # noqa: BLE001 — frontera: una ejecución rota no para a las demás
            logger.warning("orders: ejecución fallida id=%s (%s)", job.run_id, describe_error(e))
            await self._end(
                job.run_id, "unconfirmed" if sent else "failed", "internal_error",
                was="running" if sent else "pending",
            )

    async def _allowed(self, job: _Job) -> Client:
        """El aparato del encargo con lo que puede HOY."""
        if job.key_hash is None:
            raise NotAllowed("device_gone")
        try:
            client, config = await self._revalidate(job.key_hash)
        except (ClientNotFound, ClientInactive):
            raise NotAllowed("device_gone") from None
        if (
            client.user_id != job.owner_user_id
            or CONVERSATIONS_WRITE not in client.scopes
            or (client.actions is not None and "automations.write" not in client.actions)
        ):
            raise NotAllowed("not_allowed")
        if not agent_permitted(job.agent, config.allowed_agents, config.denied_agents or ()):
            if await asyncio.to_thread(_agent_waiting, job.owner_user_id, job.agent):
                raise AgentNotReady
            raise NotAllowed("agent_not_allowed")
        return client

    async def _chat(self, job: _Job, client: Client) -> Conversation:
        if job.chat_id is not None and (job.resumed or job.options["chat"] == "same"):
            chat = await self._conversations.get(job.chat_id)
            if chat is not None and chat.session_key not in self._conversations.index.sealed:
                return chat
        return await self._conversations.create(client.id, job.agent)

    async def _offer_tools(self, chat: Conversation) -> None:
        """El plugin solo da herramientas en los chats con actividad reciente: este cuenta desde ya."""
        self._conversations.index.touch(chat.id, store._now())
        await self._tools_sent()

    async def _turn(self, job: _Job, client: Client, chat: Conversation) -> None:
        answer, busy = _Answer(), self._automations.busy_chats

        async def send() -> ExclusiveOutcome:
            # Sin await entre coger el canal y usarlo: podría soltarse por no tener a nadie.
            return await self._hub.get_or_create(chat).send_exclusive(
                prompt(job), by_client_id=client.id, by_name=client.name or "", sink=answer,
                on_accepted=lambda: note_turn_safely(self._conversations, chat.id),
                on_sending=lambda: busy.add(chat.id),
            )

        task = asyncio.create_task(send(), name="order-turn")
        try:
            stopped = await self._watch(task, job, chat.id)
            sent = chat.id in busy
        except NotAllowed as e:  # perdió el acceso a medias
            await self._end(job.run_id, "failed", e.code, pause=e.code)
            return
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task})
            busy.discard(chat.id)
        if stopped == "waiting":
            await self._end(job.run_id, "waiting", None)
        elif stopped is not None:
            await self._end(job.run_id, "failed", stopped)
        elif not sent:  # el chat estuvo ocupado todo el rato: no salió nada
            await self._end(job.run_id, "failed", "not_started")
        else:
            await self._ended(job, task.result(), answer.text)

    async def _watch(
        self, task: "asyncio.Task[ExclusiveOutcome]", job: _Job, chat_id: str
    ) -> str | None:
        """Espera a que acabe. `waiting` si un permiso está a punto de caducar sin respuesta, `too_long` si
        pasa de su tiempo; None si acabó. `NotAllowed` si su persona pierde el acceso mientras tanto."""
        wait = job.options["permission"] == "wait"
        spent, last = 0.0, time.monotonic()
        checked = last
        while True:
            done, _ = await asyncio.wait({task}, timeout=TICK_S)
            if done:
                return None
            now = time.monotonic()
            if now - checked >= POLL_S:
                checked = now
                fresh = await asyncio.to_thread(_job, job.run_id)
                if fresh is None:
                    raise NotAllowed("device_gone")
                try:
                    await self._allowed(fresh)
                except AgentNotReady:
                    pass
            if chat_id not in self._automations.busy_chats:
                last = now
                continue  # aún no ha salido: los permisos que haya son de otro turno del chat
            pending = self._approvals.pending_for(chat_id)
            if not pending:
                spent += now - last
            last = now
            if spent >= RUN_MAX_S:
                return "too_long"
            cut_at = self._now_ms() + CUT_BEFORE_S * 1000
            if wait and any(a.expires_at_ms <= cut_at and not a.answering for a in pending):
                return "waiting"

    async def _ended(self, job: _Job, outcome: ExclusiveOutcome, text: str) -> None:
        if outcome.error is not None:
            unsure = outcome.error in _UNSURE
            await self._end(job.run_id, "unconfirmed" if unsure else "failed", outcome.error)
        elif outcome.cut:
            await self._end(job.run_id, "failed", "stopped")
        else:
            # Calla solo si no dice nada más que la frase: ante la duda, avisa.
            quiet = job.options["notify"] == "news" and text == NO_NEWS
            spoken = clean_display(text, SPOKEN_MAX) if job.options["voice"] == "full" else None
            await self._end(job.run_id, "done", None, notify=not quiet, spoken=spoken or None)

    async def _end(
        self, run_id: str, status: str, error: str | None, *, was: str = "running",
        pause: str | None = None, notify: bool = True, spoken: str | None = None,
    ) -> None:
        fired = await asyncio.to_thread(_end, run_id, status, error, was, pause, notify, spoken)
        if fired is not None:
            logger.info("orders: ejecución id=%s status=%s error=%s", run_id, status, error)
            await self._automations.deliver(fired)


# -- la base de datos -------------------------------------------------------------------


def _ids(status: str, expired_at: object = None) -> Sequence[str]:
    """Las ejecuciones en ese estado, por su hora; con `expired_at`, solo las que ya no pueden esperar."""
    with Session(get_engine()) as session:
        query = select(AutomationRunRecord.id).where(AutomationRunRecord.status == status)
        if expired_at is not None:
            query = query.where(col(AutomationRunRecord.deadline_at) <= expired_at)
        return session.exec(query.order_by(col(AutomationRunRecord.due_at))).all()


def _agent_waiting(user_id: str, agent: str) -> bool:
    with Session(get_engine()) as session:
        return foreign_and_waiting(session, user_id)[1] or agent.lower() in not_ready(session, user_id)


def _job(run_id: str) -> _Job | None:
    with Session(get_engine()) as session:
        run = session.get(AutomationRunRecord, run_id)
        order = session.get(AutomationRecord, run.automation_id) if run is not None else None
        if run is None or order is None or order.owner_user_id is None:
            return None
        client = session.get(ClientRecord, run.client_id) if run.client_id is not None else None
        return _Job(
            run.id, order.id, order.owner_user_id, order.agent or "", order.name or "", order.text or "",
            store.order_options(order), client.key_hash if client is not None else None,
            run.conversation_id if run.resumed else order.chat_id, run.resumed,
        )


def _start(job: _Job, chat_id: str) -> "store._Fired | None":
    """La da por empezada ANTES de enviar nada. None si ya no toca."""
    with Session(get_engine()) as session:
        write_lock(session)
        run = session.get(AutomationRunRecord, job.run_id)
        if run is None or run.status != "pending":
            return None
        run.status, run.conversation_id = "running", chat_id
        session.get_one(AutomationRecord, run.automation_id).chat_id = chat_id
        session.commit()
        return store.changed(session, run.automation_id)


def _end(
    run_id: str, status: str, error: str | None, was: str, pause: str | None, notify: bool,
    spoken: str | None,
) -> "store._Fired | None":
    """Cómo acaba (o que espera permiso) y su aviso, en una transacción. None si ya no estaba `was`."""
    with Session(get_engine()) as session:
        write_lock(session)
        run, now = session.get(AutomationRunRecord, run_id), store._now()
        if run is None or run.status != was:
            return None
        order = session.get_one(AutomationRecord, run.automation_id)
        run.status, run.error = status, error
        if status == "waiting":
            run.deadline_at = now + WAIT_MAX
        else:
            run.ended_at = now
        if pause is not None and order.status == "active":
            order.status, order.pause_reason = "paused", pause
        if not notify:
            session.commit()
            return store.changed(session, order.id)
        outcome = "paused" if pause is not None and order.status == "paused" else status
        return store.order_notice(session, order, outcome, run, spoken)
