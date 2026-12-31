"""Conversaciones (M19): reglas, índice en memoria y acceso a la BD.

Una conversación es una sesión de OpenClaw con clave `agent:{agent}:fogar-{id}`. La tabla `conversations` es solo
su índice: lo dicho y el título viven en OpenClaw (`chat.history`, `sessions.list`).

Reglas, iguales para todos los clientes (el gateway no mira el tipo de cliente):

- Un cliente puede elegir una de **sus** conversaciones o crear una (`conversation` en el
  handshake: un id o `"new"`). Esa sesión no cambia nunca de conversación por sí sola.
- Quien no elige cae en la **conversación por defecto**: una por cliente, agente y día. El día
  empieza a las `CONVERSATION_DAY_START_HOUR` (hora del hogar; sin zona, la del host) y se evalúa al empezar cada
  turno: una sesión abierta días (la tele) pasa a la del día nuevo en su primer turno tras el corte.
- Una conversación puede estar abierta en varias sesiones a la vez (5.0, #406): cada una se
  adjunta a su canal (services/channel.py). El 4102 «conversation opened elsewhere» se retiró.
- El push se enruta por su `sessionKey`: índice → conversación → su canal, que lo reparte.

Nada de esto guarda ni registra texto del usuario.
"""

import asyncio
import dataclasses
import json
import logging
import re
import time
import unicodedata
from collections.abc import Awaitable, Callable, Collection, Coroutine, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, Protocol

from sqlalchemy import delete, func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from fogar_gateway.core.config import settings
from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import (
    DEFAULT_HOME_ID,
    AutomationRecord,
    ClientRecord,
    ConversationRecord,
    HomeRecord,
    NoticeRecord,
    PersonalAgentRecord,
)
from fogar_gateway.services.attachments import Runs, stored_attachments
from fogar_gateway.services.openclaw.chat_text import extract_message_text
from fogar_gateway.services.openclaw.delivery import (
    is_message_tool,
    reply_text,
    shown_args,
    split_delivery,
)
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.schedule import load_zone
from fogar_gateway.services.teardown import Teardown
from fogar_gateway.services.text import clean_display
from fogar_gateway.services.turn_progress import (
    MAX_STEPS,
    safe_tool_name,
    step_detail,
    step_input,
    step_output,
)

logger = logging.getLogger(__name__)

Kind = Literal["default", "created"]
# `conversation` del handshake que pide una conversación nueva.
NEW = "new"
_KEY_PREFIX = "fogar-"

# Reloj de pared local del host (sin zona), como el `atHour` de OpenClaw. Los tests lo cambian.
_now: Callable[[], datetime] = datetime.now

# sessions.list: filas por página y tope de páginas (títulos).
_LIST_PAGE = 500
_LIST_MAX_PAGES = 20


def session_key_for(agent: str, conversation_id: str) -> str:
    # En minúsculas, como la guarda OpenClaw (core/session_key.py).
    return f"agent:{agent}:{_KEY_PREFIX}{conversation_id}".lower()


def conversation_day(now: datetime | None = None, timezone: str | None = None) -> date:
    """El día de las conversaciones por defecto: empieza a las CONVERSATION_DAY_START_HOUR del
    hogar (`timezone`) o, sin zona, del host."""
    now = now if now is not None else _now()
    if (tz := load_zone(timezone)) is not None:
        now = now.astimezone(tz)
    return (now - timedelta(hours=settings.CONVERSATION_DAY_START_HOUR)).date()


@dataclass(frozen=True)
class Conversation:
    id: str
    client_id: str
    agent: str
    session_key: str
    kind: Kind
    day: date | None = None
    # M20: el hogar y el dueño salen del dispositivo al guardarla (`_stamp`). Sin dueño, del hogar.
    home_id: str = DEFAULT_HOME_ID
    owner_user_id: str | None = None
    # #480: el último turno (o la creación, salvo en las del día), en UTC; `note_turn` lo tiene
    # al día en el índice.
    # No cuenta para la igualdad: una conversación igual no vuelve a avisar al índice.
    active_at: datetime | None = dataclasses.field(default=None, compare=False)

    @classmethod
    def from_record(cls, r: ConversationRecord) -> "Conversation":
        # Filas de antes de C-1 pueden tener el agente en mayúsculas; OpenClaw usa minúsculas.
        # La del día que crea el handshake y en la que nadie habló no es actividad (None).
        last = r.last_turn_at or (None if r.kind == "default" else r.created_at)
        return cls(
            r.id, r.client_id, r.agent.lower(), r.session_key.lower(), r.kind, r.day,  # type: ignore[arg-type]
            r.home_id, r.owner_user_id, _utc(last) if last is not None else None,
        )

    def visible_to(self, home_id: str, user_id: str | None) -> bool:
        """M20: del mismo hogar y, si es privada, solo para su dueño. Un dispositivo del hogar
        (`user_id` None) ve solo las del hogar; uno personal, las del hogar y las suyas."""
        return self.home_id == home_id and self.owner_user_id in (None, user_id)


class ConversationNotFound(Exception):
    """El id no existe o no es visible para quien la pide (no se distingue: no se revela que
    existe)."""


class ConversationClientMissing(Exception):
    """El cliente ya no existe (borrado a la vez): la clave foránea rechazó el alta."""


class _Requester(Protocol):
    async def request(self, method: str, params: dict, timeout: float = ...) -> dict: ...


class ConversationIndex:
    """`session_key` → conversación, en memoria: cargado de la BD al arrancar y al día con cada
    alta. Lo usa el reparto de push (`ChannelHub.channel_for`). Solo se toca desde el hilo del
    loop (los métodos async de ConversationService lo actualizan al volver del hilo de la BD)."""

    def __init__(self) -> None:
        self._by_key: dict[str, Conversation] = {}
        # Las que se están eliminando o ya se eliminaron: un `chat.send` a su clave crearía una
        # sesión vacía. Para el índice no existen y el cliente de OpenClaw no les escribe (comparte
        # este conjunto). shortcut: las eliminadas se quedan hasta reiniciar (unos bytes cada una).
        self.sealed: set[str] = set()
        # #480: avisa (síncrono, en el loop) cuando cambia el índice; el enlace con el plugin
        # reenvía las audiencias. Una conversación que ya estaba igual no avisa.
        self.on_change: Callable[[], None] | None = None

    def add(self, conversation: Conversation) -> None:
        if self._by_key.get(conversation.session_key) == conversation:
            return
        self._by_key[conversation.session_key] = conversation
        self._changed()

    def get(self, session_key: str) -> Conversation | None:
        return None if session_key in self.sealed else self._by_key.get(session_key)

    def seal(self, session_key: str) -> None:
        self.sealed.add(session_key)
        self._changed()

    def unseal(self, session_key: str) -> None:
        self.sealed.discard(session_key)
        self._changed()

    def unfinished(self) -> list[Conversation]:
        """Las cerradas cuya fila sigue: borrados en curso o a medias."""
        return [c for c in self._by_key.values() if c.session_key in self.sealed]

    def remove(self, session_key: str) -> None:
        self._by_key.pop(session_key, None)

    def replace_all(self, conversations: list[Conversation]) -> None:
        self._by_key = {c.session_key: c for c in conversations}
        self._changed()

    def touch(self, conversation_id: str, at: datetime) -> None:
        """Un turno en la conversación: su `active_at`. Avisa solo si cambia el día de la
        actividad (así una que vuelve a hablarse reentra en las audiencias del plugin sin un
        aviso por turno)."""
        conv = next((c for c in self._by_key.values() if c.id == conversation_id), None)
        if conv is None:
            return
        self._by_key[conv.session_key] = dataclasses.replace(conv, active_at=at)
        if conv.active_at is None or conv.active_at.date() != at.date():
            self._changed()

    def _changed(self) -> None:
        cb = self.on_change
        if cb is None:
            return
        try:
            cb()
        except Exception as e:  # noqa: BLE001 — frontera: un aviso ajeno no rompe el índice
            logger.warning("conversation index on_change failed (%s)", describe_error(e))

    def __iter__(self) -> Iterator[Conversation]:
        return iter([c for c in self._by_key.values() if c.session_key not in self.sealed])

    def __len__(self) -> int:
        return len(self._by_key)


@dataclass(frozen=True)
class ConversationRow:
    """Una fila de `/conversations` (sin título: lo pone la ruta desde OpenClaw)."""

    record: ConversationRecord
    client_name: str


class ConversationService:
    """La tabla `conversations` y su índice. Toda la E/S de SQLite va a un hilo (como db_client)."""

    def __init__(self, engine: Any = None) -> None:
        self._engine = engine
        self.index = ConversationIndex()

    def _get_engine(self) -> Any:
        return self._engine if self._engine is not None else get_engine()

    # ── Lectura y alta ────────────────────────────────────────────────────

    async def load(self) -> None:
        """Carga el índice desde la BD (al arrancar)."""
        rows, deleting = await asyncio.to_thread(self._load)
        self.index.sealed.update(deleting)
        self.index.replace_all(rows)

    def _load(self) -> tuple[list[Conversation], list[str]]:
        with Session(self._get_engine()) as s:
            records = s.exec(select(ConversationRecord)).all()
            return (
                [Conversation.from_record(r) for r in records],
                [r.session_key.lower() for r in records if r.deleting_at is not None],
            )

    async def default_for(self, client_id: str, agent: str, day: date | None = None) -> Conversation:
        """La conversación por defecto de (cliente, agente, día); la crea si no existe."""
        conv = await asyncio.to_thread(self._default_for, client_id, agent, day)
        self.index.add(conv)
        return conv

    async def today(self, client_id: str) -> date:
        """El día de hoy de las conversaciones en el hogar del dispositivo."""
        return await asyncio.to_thread(self._today, client_id)

    def _today(self, client_id: str) -> date:
        with Session(self._get_engine()) as s:
            return _home_day(s, client_id)

    def _default_for(self, client_id: str, agent: str, day: date | None) -> Conversation:
        with Session(self._get_engine()) as s:
            day = day if day is not None else _home_day(s, client_id)
            found = self._find_default(s, client_id, agent, day)
            if found is not None:
                return Conversation.from_record(found)
            record = _new_record(client_id, agent, "default", day)
            _stamp(s, record)
            s.add(record)
            try:
                s.commit()
            except IntegrityError:
                s.rollback()
                _require_client(s, client_id)
                # Otra sesión del mismo cliente la creó a la vez (índice único): es esa.
                found = self._find_default(s, client_id, agent, day)
                if found is None:
                    raise
                return Conversation.from_record(found)
            s.refresh(record)
            return Conversation.from_record(record)

    @staticmethod
    def _find_default(s: Session, client_id: str, agent: str, day: date) -> ConversationRecord | None:
        return s.exec(
            select(ConversationRecord).where(
                ConversationRecord.client_id == client_id,
                func.lower(ConversationRecord.agent) == agent.lower(),
                ConversationRecord.day == day,
                ConversationRecord.kind == "default",
            )
            # "Main" y "main" pueden convivir (filas de antes de C-1): siempre la misma, la usada.
            .order_by(col(ConversationRecord.turn_count).desc(), col(ConversationRecord.created_at))
        ).first()

    async def create(self, client_id: str, agent: str) -> Conversation:
        """Una conversación nueva (`kind: created`) del cliente."""
        return await self.save(new_conversation(client_id, agent))

    async def save(self, conversation: Conversation) -> Conversation:
        """Guarda una conversación de `new_conversation` (el handshake con `"new"` la guarda
        solo si la sesión pasa el health check: auditoría 3.0, C-3)."""
        conv = await asyncio.to_thread(self._save, conversation)
        self.index.add(conv)
        return conv

    def _save(self, conversation: Conversation) -> Conversation:
        c = conversation
        with Session(self._get_engine()) as s:
            record = ConversationRecord(
                id=c.id, client_id=c.client_id, agent=c.agent, session_key=c.session_key, kind=c.kind,
                day=c.day,
            )
            _stamp(s, record)
            s.add(record)
            try:
                s.commit()
            except IntegrityError:
                s.rollback()
                _require_client(s, c.client_id)
                raise
            s.refresh(record)
            return Conversation.from_record(record)

    async def get(self, conversation_id: str) -> Conversation | None:
        return await asyncio.to_thread(self._get, conversation_id)

    def _get(self, conversation_id: str) -> Conversation | None:
        with Session(self._get_engine()) as s:
            record = s.get(ConversationRecord, conversation_id)
            return Conversation.from_record(record) if record is not None else None

    async def note_turn(self, conversation_id: str) -> None:
        """Un turno empieza en la conversación: `turn_count + 1` y `last_turn_at` (también
        en el índice, antes de escribir: la actividad vale aunque falle la BD)."""
        at = datetime.now(UTC)
        self.index.touch(conversation_id, at)
        await asyncio.to_thread(self._note_turn, conversation_id, at)

    def _note_turn(self, conversation_id: str, at: datetime) -> None:
        with Session(self._get_engine()) as s:
            s.exec(  # type: ignore[call-overload]
                update(ConversationRecord)
                .where(col(ConversationRecord.id) == conversation_id)
                .values(turn_count=ConversationRecord.turn_count + 1, last_turn_at=at)
            )
            s.commit()

    async def set_archived(self, conversation_id: str, archived: bool) -> bool:
        """La saca de la lista o la devuelve; si cambió algo."""
        return await asyncio.to_thread(self._set_archived, conversation_id, archived)

    def _set_archived(self, conversation_id: str, archived: bool) -> bool:
        at = col(ConversationRecord.archived_at)
        with Session(self._get_engine()) as s:
            changed = s.exec(  # type: ignore[call-overload]
                update(ConversationRecord)
                .where(
                    col(ConversationRecord.id) == conversation_id,
                    at.is_(None) if archived else at.is_not(None),
                )
                .values(archived_at=datetime.now(UTC) if archived else None)
            ).rowcount
            s.commit()
        return bool(changed)

    async def set_deleting(self, conversation: Conversation, deleting: bool) -> None:
        """Que un reinicio no la reabra a medias. Suelta también su día (la siguiente del día es
        otra); al desmarcarla lo recupera si nadie lo ha cogido."""

        def write(at: datetime | None, day: date | None) -> None:
            with Session(self._get_engine()) as s:
                s.execute(
                    update(ConversationRecord)
                    .where(col(ConversationRecord.id) == conversation.id)
                    .values(deleting_at=at, day=day)
                )
                s.commit()

        if deleting:
            await asyncio.to_thread(write, datetime.now(UTC), None)
            return
        try:
            await asyncio.to_thread(write, None, conversation.day)
        except IntegrityError:
            await asyncio.to_thread(write, None, None)

    async def agent_leaving(self, agent: str) -> bool:
        """¿Está eliminado y aún recuperable? Mientras tanto OpenClaw no lo tiene: sus sesiones siguen en su
        carpeta aunque parezca que no existen."""

        def read() -> bool:
            with Session(self._get_engine()) as s:
                row = s.get(PersonalAgentRecord, agent.lower())
                return row is not None and row.purge_at is not None

        return await asyncio.to_thread(read)

    async def delete(self, conversation: Conversation) -> None:
        """Borra la fila. Lo programado desde ella sigue sin conversación (`ON DELETE SET NULL`) y
        guarda su agente: quien no puede usarlo sigue sin verlo (`Viewer.sees`). Lo que un aviso
        iba a leer en voz alta es texto del chat: se borra."""

        def write() -> None:
            with Session(self._get_engine()) as s:
                s.execute(
                    update(AutomationRecord)
                    .where(
                        col(AutomationRecord.conversation_id) == conversation.id,
                        col(AutomationRecord.agent).is_(None),
                    )
                    .values(agent=conversation.agent)
                )
                s.execute(
                    update(NoticeRecord)
                    .where(col(NoticeRecord.conversation_id) == conversation.id)
                    .values(spoken=None)
                )
                s.execute(
                    delete(ConversationRecord).where(col(ConversationRecord.id) == conversation.id)
                )
                s.commit()

        await asyncio.to_thread(write)
        self.index.remove(conversation.session_key)

    async def list_rows(
        self,
        client_id: str | None = None,
        *,
        archived: bool = False,
        visible_to: tuple[str, str | None] | None = None,
        agents: frozenset[str] | None = None,
    ) -> list[ConversationRow]:
        """Todas (o las de un cliente), la última en hablarse primero. Sin las del día en
        las que nunca se habló: las crea el handshake de un cliente que conecta y calla.
        `visible_to=(home_id, user_id)` deja solo las que esa persona puede ver; sin él, todas
        (la máquina: la CLI con `ADMIN_TOKEN`). Las archivadas, solo con `archived`. Con `agents`, solo las de esos agentes y las
        propias, como `authorize` (`_sees_conversation`)."""
        return await asyncio.to_thread(self._list, client_id, None, visible_to, agents, archived)

    async def row(self, conversation_id: str) -> ConversationRow | None:
        rows = await asyncio.to_thread(self._list, None, conversation_id, None)
        return rows[0] if rows else None

    def _list(
        self,
        client_id: str | None,
        conversation_id: str | None,
        visible_to: tuple[str, str | None] | None,
        agents: frozenset[str] | None = None,
        archived: bool = False,
    ) -> list[ConversationRow]:
        with Session(self._get_engine()) as s:
            query = select(ConversationRecord, ClientRecord.name).join(
                ClientRecord, col(ClientRecord.id) == ConversationRecord.client_id
            )
            if client_id is not None:
                query = query.where(ConversationRecord.client_id == client_id)
            if visible_to is not None:
                home_id, user_id = visible_to
                query = query.where(
                    ConversationRecord.home_id == home_id,
                    or_(
                        col(ConversationRecord.owner_user_id).is_(None),
                        col(ConversationRecord.owner_user_id) == user_id,
                    ),
                )
                if agents is not None:
                    allowed = func.lower(ConversationRecord.agent).in_(agents)
                    # `== None` sería IS NULL: las del hogar no son de un aparato del hogar.
                    query = query.where(
                        allowed if user_id is None
                        else or_(allowed, col(ConversationRecord.owner_user_id) == user_id)
                    )
            if conversation_id is not None:
                query = query.where(ConversationRecord.id == conversation_id)
            else:
                query = query.where(
                    or_(col(ConversationRecord.kind) != "default", col(ConversationRecord.turn_count) > 0),
                    col(ConversationRecord.archived_at).is_not(None) == archived,
                )
            rows = [ConversationRow(record, name) for record, name in s.exec(query).all()]
        rows.sort(key=lambda r: _utc(r.record.last_turn_at or r.record.created_at), reverse=True)
        return rows


def new_conversation(client_id: str, agent: str) -> Conversation:
    """Una conversación nueva (`created`), aún sin guardar (`ConversationService.save`)."""
    return Conversation.from_record(_new_record(client_id, agent, "created", None))


def _stamp(s: Session, record: ConversationRecord) -> None:
    """Hogar y dueño de la conversación, los de su dispositivo (M20): la de un dispositivo
    personal es de su usuario; la de uno del hogar, del hogar."""
    client = s.get(ClientRecord, record.client_id)
    if client is None:
        raise ConversationClientMissing()
    record.home_id, record.owner_user_id = client.home_id, client.user_id


def _home_day(s: Session, client_id: str) -> date:
    timezone = s.exec(
        select(HomeRecord.timezone)
        .join(ClientRecord, col(ClientRecord.home_id) == HomeRecord.id)
        .where(ClientRecord.id == client_id)
    ).first()
    return conversation_day(timezone=timezone)


def _require_client(s: Session, client_id: str) -> None:
    """Tras un IntegrityError: si el cliente ya no existe, fue la clave foránea."""
    if s.get(ClientRecord, client_id) is None:
        raise ConversationClientMissing() from None


def _new_record(
    client_id: str, agent: str, kind: Kind, day: date | None, *, session_key: str | None = None
) -> ConversationRecord:
    record = ConversationRecord(client_id=client_id, agent=agent, kind=kind, day=day, session_key="")
    record.session_key = session_key or session_key_for(agent, record.id)
    return record


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _ms_to_datetime(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value / 1000, UTC)
    except (OverflowError, OSError, ValueError):
        return None


async def list_openclaw_sessions(orchestrator: _Requester) -> list[dict]:
    """Todas las sesiones de OpenClaw (`sessions.list`, archivadas incluidas), paginando.

    Cada fila trae su título (`includeDerivedTitles`). Lanza lo que lance
    `orchestrator.request` (OpenClaw caído, rechazo)."""
    rows: list[dict] = []
    offset = 0
    for _ in range(_LIST_MAX_PAGES):
        params: dict[str, Any] = {
            "limit": _LIST_PAGE, "offset": offset, "archived": "all", "includeDerivedTitles": True,
        }
        payload = await orchestrator.request("sessions.list", params)
        page = payload.get("sessions") if isinstance(payload, dict) else None
        if not isinstance(page, list):
            break
        rows.extend(r for r in page if isinstance(r, dict) and isinstance(r.get("key"), str))
        next_offset = payload.get("nextOffset")
        if not payload.get("hasMore") or not isinstance(next_offset, int) or next_offset <= offset:
            break
        offset = next_offset
    return rows


# Vida de los títulos leídos de OpenClaw (como la caché de /system/access): la lista de
# conversaciones no recorre `sessions.list` entero en cada petición.
TITLES_TTL_S = 20.0
# Lo que se recuerda un fallo al leerlos (OpenClaw caído o colgado).
TITLES_FAILURE_TTL_S = 5.0


class TitleCache:
    """`sessionKey` → título, de `sessions.list` (con títulos derivados), cacheado TITLES_TTL_S.

    Las peticiones a la vez esperan la misma lectura (una tarea compartida: si una petición se
    cancela, la lectura sigue para las demás). Un fallo se recuerda TITLES_FAILURE_TTL_S: con
    OpenClaw colgado, las listas salen enseguida sin títulos en vez de esperar cada una su tope.

    Only an empty or forgotten cache (never read, or `forget` after a change) makes `get` wait.
    One that merely aged past TITLES_TTL_S answers at once with the last good read and refreshes
    behind (one read at a time); a failed refresh keeps that read.

    Abrir una conversación no espera esa lectura (`known`): sale con lo último que se sabe y
    refresca detrás. Por eso un cambio hecho por el gateway se apunta aquí además de olvidar."""

    def __init__(self) -> None:
        self._titles: dict[str, str] = {}
        self._groups: dict[str, str] = {}  # sessionKey → `category` (su grupo en OpenClaw)
        self._at: float | None = None
        self._failed_at: float | None = None
        self._fetch: asyncio.Task | None = None
        self._reads: set[asyncio.Task] = set()  # todas las vivas, también las que `forget` soltó
        self._generation = 0  # bumped by `forget`: a read that began before it is not kept

    async def get(self, orchestrator: _Requester) -> dict[str, str]:
        if self._at is not None:
            self._refresh(orchestrator)
            return self._titles
        if self._within(self._failed_at, TITLES_FAILURE_TTL_S):
            return {}
        return await asyncio.shield(self._reading(orchestrator))

    def known(self, orchestrator: _Requester, session_key: str) -> tuple[str | None, str | None]:
        """El título y el grupo de una sesión según la última lectura buena, aunque esté caducada,
        sin esperar nunca: si toca, la lectura siguiente empieza detrás. (None, None) si no se
        sabe (aún no hubo lectura, o la sesión es nueva)."""
        self._refresh(orchestrator)
        return self._titles.get(session_key), self._groups.get(session_key)

    def _refresh(self, orchestrator: _Requester) -> None:
        """Starts a read behind if the last good one aged out (and no failure is remembered)."""
        if not self._within(self._at, TITLES_TTL_S) and not self._within(
            self._failed_at, TITLES_FAILURE_TTL_S
        ):
            self._reading(orchestrator)

    @staticmethod
    def _within(at: float | None, ttl: float) -> bool:
        return at is not None and time.monotonic() - at < ttl

    def _reading(self, orchestrator: _Requester) -> asyncio.Task:
        """La lectura en marcha, o una nueva."""
        if self._fetch is None or self._fetch.done():
            self._fetch = asyncio.create_task(self._read(orchestrator), name="conversation_titles")
            self._reads.add(self._fetch)
            self._fetch.add_done_callback(self._reads.discard)
        return self._fetch

    async def _read(self, orchestrator: _Requester) -> dict[str, str]:
        generation = self._generation
        try:
            rows = await list_openclaw_sessions(orchestrator)
        except Exception as e:  # noqa: BLE001 — frontera: sin OpenClaw la lista sale sin títulos
            logger.info(f"Conversations without titles: OpenClaw did not answer ({describe_error(e)})")
            self._failed_at = time.monotonic()
            return {}
        titles = {r["key"]: t for r in rows if (t := session_title(r)) is not None}
        if generation != self._generation:
            return titles  # a change landed while reading: answer with it, keep nothing stale
        self._titles = titles
        self._groups = {r["key"]: g for r in rows if (g := session_group(r)) is not None}
        self._at, self._failed_at = time.monotonic(), None
        return self._titles

    @property
    def failed(self) -> bool:
        """The last read failed (OpenClaw down or hung): `get` then holds nothing newer than the
        last good read (or nothing), so a title missing from it means «unknown», not «none»."""
        return self._failed_at is not None

    @property
    def groups(self) -> dict[str, str]:
        """El grupo de cada sesión, de la misma lectura que `get` (vacío si `get` lo está por un
        fallo; tras uno de un refresco, los de la última lectura buena, como `get`)."""
        return {} if self._at is None and self._failed_at is not None else self._groups

    def forget(self) -> None:
        """After a group or a title changed: the next list reads `sessions.list` again. A read
        already in flight may carry the old state: it is neither kept nor joined. `known` keeps
        answering the last read: a change made by the gateway goes through the methods below."""
        self._at = None
        self._generation += 1
        self._fetch = None

    def reconnected(self) -> None:
        """OpenClaw is back: changes may have been missed and a failure seen during the drop
        says nothing now, so the next list waits for a fresh read."""
        self._failed_at = None
        self.forget()

    def title_set(self, session_key: str, title: str) -> None:
        self._titles = {**self._titles, session_key: title}
        self.forget()

    def deleted(self, session_key: str) -> None:
        self._titles = {k: t for k, t in self._titles.items() if k != session_key}
        self.group_set(session_key, None)

    def group_set(self, session_key: str, group: str | None) -> None:
        self._groups = {k: g for k, g in self._groups.items() if k != session_key}
        if group is not None:
            self._groups[session_key] = group
        self.forget()

    def group_renamed(self, name: str, to: str | None) -> None:
        """`to` None: the group was deleted and its sessions have none."""
        renamed = {k: to if g == name else g for k, g in self._groups.items()}
        self._groups = {k: g for k, g in renamed.items() if g is not None}
        self.forget()

    async def aclose(self) -> None:
        async with Teardown("títulos de conversaciones") as td:
            for read in list(self._reads):
                await td.cancel(read, "lectura de títulos", 5.0)


def session_title(row: dict) -> str | None:
    """The title of a `sessions.list` row: what OpenClaw shows (`derivedTitle`, `displayName`,
    `label` or `autoLabel`, in that order), or None. `autoLabel` is the one `ConversationTitler`
    stores (#451)."""
    for field in ("derivedTitle", "displayName", "label", "autoLabel"):
        value = row.get(field)
        if isinstance(value, str) and (title := " ".join(split_delivery(value)[0].split())):  # a model may have written it
            return title
    return None


TITLE_MAX_CHARS = 60
# `sessions.title.prepare` takes at most this many characters of the message (its schema).
TITLE_SOURCE_MAX_CHARS = 1000
# The utility model answers in a few seconds; a stuck one must not hold the task for long.
TITLE_PREPARE_TIMEOUT_S = 20.0
# shortcut: an abbreviation such as «e.g.» or «p. ej.» ends the sentence early; add a list of
# them if titles come out cut in the middle.
_SENTENCE_END = re.compile(r"[.!?…]+(?:\s|$)")


def _clip_title(text: str) -> str | None:
    """`text` as a one-line title: no control, bidi or invisible characters (`clean_display`),
    whitespace collapsed, first letter capitalised (after a leading «¿» or «¡»), at most
    TITLE_MAX_CHARS characters (cut with «…»); None if nothing is left. The input is cut first:
    it may be a whole message."""
    line = " ".join(clean_display(text[:1000], 1000).split())
    if not line:
        return None
    i = 1 if line[0] in "¿¡" and len(line) > 1 else 0
    line = line[:i] + line[i].upper() + line[i + 1 :]
    return line if len(line) <= TITLE_MAX_CHARS else line[: TITLE_MAX_CHARS - 1].rstrip() + "…"


def is_slash_command(text: str) -> bool:
    """A slash command (`/new`, `/model …`), also behind invisible characters."""
    return clean_display(text[:50], 50, one_line=False).lstrip().startswith("/")


# The head of a chat message as OpenClaw (2026.12.x) reads it for its orders, directives and `!`
# commands: NFC, past spaces, its timestamp prefix, mentions and `Delivery:` lines; it is one if it
# starts with `/`, with `!` (not a Markdown image, `![…](` / `![…][`) or with `approve`. Its inbound
# metadata markers count anywhere.
_COMMAND_HEAD = re.compile(r"/|!(?!\[[^\r\n]*\](?:\(|\[))|approve(?:[\s:@]|$)", re.IGNORECASE)
_COMMAND_PREFIXES = re.compile(
    r"(?:\[[A-Za-z]{3} \d{4}-\d{2}-\d{2} \d{2}:\d{2}[^\]]*\]\s*"  # its timestamp prefix
    r"|(?:@\S+|<@[^>\s]*>)[\s,:]*"  # a mention of the bot
    r"|Delivery:[^\n]*\s*)*"  # one of its delivery hints
)
_COMMAND_METADATA = ("\u27e6openclaw:ctx\u27e7", "<active_memory_plugin>")


def is_openclaw_command(text: str) -> bool:
    """Whether OpenClaw would take `text` as one of its orders, directives or `!` commands (above).
    Invisible characters are skipped too: errs towards yes, never towards no."""
    clean = unicodedata.normalize("NFC", clean_display(text, len(text) + 1, one_line=False))
    if any(marker in clean for marker in _COMMAND_METADATA):
        return True
    head = clean.lstrip()
    prefixes = _COMMAND_PREFIXES.match(head)
    return _COMMAND_HEAD.match(head, prefixes.end() if prefixes is not None else 0) is not None


def fallback_title(text: str) -> str | None:
    """A title from the message alone, with no model (#451): its first sentence, capitalised
    and cut to TITLE_MAX_CHARS. None for a slash command (`/new`, `/model …`: not a topic) or a
    message with no words."""
    if is_slash_command(text):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    first_line = stripped.splitlines()[0]
    end = _SENTENCE_END.search(first_line)
    sentence = first_line[: end.end()] if end else first_line
    return _clip_title(sentence.rstrip(" .…"))


class ConversationTitler:
    """Gives a conversation its title when the turn of its first message opens (#451).

    OpenClaw auto-titles only some session keys (`dashboard:*`, `ios-*`, `node-*`), never the
    gateway's `fogar-*`, so the gateway asks for it: `sessions.title.prepare` (the utility
    model), else the message's first sentence (`fallback_title`); it stores it with
    `sessions.patch {key, autoLabel}` (not `label`: that one must be unique and is the user's).
    A conversation that already has a title is left alone. Everything runs in the background
    and a failure only logs its type: the message's text never goes to a log."""

    def __init__(
        self,
        orchestrator: _Requester,
        titles: TitleCache,
        spawn: Callable[[Coroutine[Any, Any, None], str], object],
    ) -> None:
        self._orchestrator = orchestrator
        self._titles = titles
        self._spawn = spawn
        # shortcut: one key per conversation that had a turn since the process started, never
        # pruned (a few bytes each); a titling that failed is not retried until the restart.
        self._tried: set[str] = set()

    def note_message(self, session_key: str, agent: str, text: str) -> None:
        """A user message of `session_key` whose turn opened: titles the conversation the first time
        (a slash command is skipped: the next normal message is the one). Never raises."""
        key = session_key.lower()
        if key in self._tried or is_slash_command(text) or not text.strip():
            return
        self._tried.add(key)
        try:
            self._spawn(self._title(session_key, agent, text), "conversation_title")
        except Exception as e:  # noqa: BLE001 — boundary: a title never breaks the turn
            logger.warning(f"Could not start titling a conversation ({describe_error(e)})")

    async def _title(self, session_key: str, agent: str, text: str) -> None:
        try:
            known = await self._titles.get(self._orchestrator)
            if self._titles.failed:
                # Unknown whether it has a title: writing could overwrite one (C3). Try again
                # with the next message.
                self._tried.discard(session_key.lower())
                return
            if session_key.lower() in known:
                return  # it has one (`label`, `displayName` or `autoLabel`): not ours to change
            title = await self._prepared(agent, text) or fallback_title(text)
            if title is None:
                return
            await self._orchestrator.request("sessions.patch", {"key": session_key, "autoLabel": title})
            self._titles.title_set(session_key.lower(), title)
        except Exception as e:  # noqa: BLE001 — boundary: without a title the conversation stays as it was
            logger.warning(f"Could not store a conversation title ({describe_error(e)})")

    async def _prepared(self, agent: str, text: str) -> str | None:
        """The utility model's title, or None (no model, a failure, an empty or odd answer)."""
        params = {"agentId": agent, "message": text[:TITLE_SOURCE_MAX_CHARS]}
        try:
            payload = await self._orchestrator.request(
                "sessions.title.prepare", params, TITLE_PREPARE_TIMEOUT_S
            )
        except Exception as e:  # noqa: BLE001 — boundary: the fallback takes over
            logger.info(f"Model title not available ({describe_error(e)})")
            return None
        title = payload.get("title") if isinstance(payload, dict) else None
        return _clip_title(split_delivery(title)[0]) if isinstance(title, str) else None


def session_group(row: dict) -> str | None:
    """El grupo de una fila de `sessions.list` (`category`; OpenClaw la omite sin grupo), o None."""
    value = row.get("category")
    return value if isinstance(value, str) and value else None


# How OpenClaw 2026.12.17 spells tool rows (`dist/tool-content-*.mjs`: types compared lower-cased,
# ids from any of these fields, `isError ?? is_error`) and what green-house returned live: the
# `claude-cli` runtime sends `toolcall` and `tool_result` parts in one assistant row; the embedded
# one sends `toolCall` parts and separate `toolResult` rows.
_TOOL_CALL_TYPES = frozenset({"toolcall", "tool_call", "tooluse", "tool_use"})
_TOOL_RESULT_TYPES = frozenset({"toolresult", "tool_result"})
_TOOL_RESULT_ROLES = frozenset({"toolResult", "tool_result", "tool", "function"})
_TOOL_ID_FIELDS = ("id", "tool_call_id", "toolCallId", "tool_use_id", "toolUseId")
# A result may carry an `id` of its own (not its call's): the call-id fields win, `id` is the last resort.
_RESULT_ID_FIELDS = ("tool_call_id", "toolCallId", "tool_use_id", "toolUseId", "id")


def _part_type(part: dict) -> str:
    """The type of a content part, lower-cased (OpenClaw compares tool types that way)."""
    kind = part.get("type")
    return kind.lower() if isinstance(kind, str) else ""


def _tool_id(block: dict, fields: tuple[str, ...] = _TOOL_ID_FIELDS) -> str | None:
    """The id of a tool call (or, with `_RESULT_ID_FIELDS`, of a result), whichever way it is spelled."""
    return next((v for f in fields if isinstance(v := block.get(f), str) and v), None)


def _apply_result(by_call: dict[str, tuple[object, dict]], block: dict) -> None:
    """Close the step a tool result (a `toolResult` row or a `tool_result` part) belongs to. Each step comes
    with its tool's own name: what `message` answers may name what it sent, and is not shown."""
    call_id = _tool_id(block, _RESULT_ID_FIELDS)
    if call_id is None or call_id not in by_call:
        return
    name, step = by_call[call_id]
    if block.get("isError") is True or block.get("is_error") is True:
        step["state"] = "failed"
    if not is_message_tool(name):
        step["output"] = step_output(_result_text(block.get("content")))


def _u16(text: str) -> int:
    """Su largo en unidades UTF-16: el que cuenta la web (`String.length`) para cortar el texto."""
    return len(text.encode("utf-16-le")) // 2


def _call_args(part: dict) -> object:
    """Los argumentos de una parte `toolCall` (`arguments`, o `input` en la grafía antigua); un
    texto JSON se lee, y si no se puede se queda como texto."""
    args = part.get("arguments", part.get("input"))
    if isinstance(args, str):
        try:
            return json.loads(args)
        except ValueError:
            return args
    return args


def _result_text(content: object) -> str | None:
    """El texto de una fila `toolResult` (un texto, o bloques `{type: "text", text}`)."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    texts = [b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
    return "\n".join(t for t in texts if t) or None


def history_messages(raw: object, going: Collection[str] = ()) -> list[dict]:
    """The messages of `chat.history` normalised to `{id, role, text, timestamp}`: only `user` and
    `assistant` with text or `attachments` (no notices or empty rows), oldest first.
    `id` is OpenClaw's (`__openclaw.id`, the same as its `session.message`; 5.0). `going`: the runs that are
    not over (a file one of them hands over is on its way).

    Each assistant reply also carries `steps`: the tools used since the previous message (assistant
    `toolCall` parts, spelled `toolcall` by the `claude-cli` runtime; the result is a `toolResult`
    row or a `tool_result` part in the same row, and `isError` or `is_error` marks the step
    `failed`), each `{name, state, detail, input, output, at}`: a safe name, what shows of the call,
    clipped as live (`turn_progress.step_*`, 5.10), and `at`, where it falls in the reply text (in
    UTF-16 units: 0 = before the text; steps of earlier rows with no text go at 0). No durations:
    OpenClaw does not store when each one started (5.9)."""
    out: list[dict] = []
    steps: list[dict] = []  # los de filas sin texto, que esperan a su respuesta con texto
    by_call: dict[str, tuple[object, dict]] = {}
    runs = Runs(raw, going)
    for message in raw if isinstance(raw, list) else []:
        if not isinstance(message, dict) or message.get("display") is False:
            continue
        role = message.get("role")
        if role == "user":
            # shortcut: los pasos de un turno sin respuesta con texto se pierden; si hace falta
            # enseñarlos, que el turno fallido tenga su propia fila.
            steps, by_call = [], {}
        elif role in _TOOL_RESULT_ROLES:
            _apply_result(by_call, message)
            continue
        if role not in ("user", "assistant"):
            continue
        full = reply_text(message)[0] if role == "assistant" else extract_message_text(message)
        text = full.strip()
        row: list[dict] = []
        if role == "assistant":
            lead = len(full) - len(full.lstrip())
            parts = content if isinstance(content := message.get("content"), list) else []
            for n, part in enumerate(parts):
                if not isinstance(part, dict):
                    continue
                kind = _part_type(part)
                if kind in _TOOL_RESULT_TYPES:
                    _apply_result(by_call, part)
                elif kind in _TOOL_CALL_TYPES and len(steps) + len(row) < MAX_STEPS:
                    args = shown_args(part.get("name"), _call_args(part))
                    before = reply_text({"content": parts[:n]})[0]  # el texto de la fila antes de ella
                    step = {
                        "name": safe_tool_name(part.get("name")), "state": "done",
                        "detail": step_detail(args), "input": step_input(args), "output": None,
                        "at": _u16(text[: max(0, len(before) - lead)]),
                    }
                    row.append(step)
                    if (call_id := _tool_id(part)) is not None:
                        by_call[call_id] = part.get("name"), step
        files = stored_attachments(message, runs)
        if not text and not files:
            for step in row:
                step["at"] = 0
            steps += row
            continue
        timestamp = _ms_to_datetime(message.get("timestamp"))
        meta = message.get("__openclaw")
        oc_id = meta.get("id") if isinstance(meta, dict) else None
        item = {
            "id": oc_id if isinstance(oc_id, str) else None,
            "role": role, "text": text, "timestamp": timestamp,
        }
        if role == "assistant":
            for step in steps:
                step["at"] = 0
            item["steps"], steps = steps + row, []
        if files:
            item["attachments"] = files
        out.append(item)
    return out


class SessionConversation:
    """La conversación de una sesión viva y su cambio de día (lo usa `TurnController`).

    `explicit`: la sesión eligió conversación en el handshake; nunca cambia sola. Si no, en una
    conversación por defecto, `refresh()` (al empezar cada turno del usuario) la pasa a la del
    día de hoy y avisa con `on_move(anterior, nueva)`.
    """

    def __init__(
        self,
        conversation: Conversation,
        *,
        explicit: bool,
        service: ConversationService | None = None,
        index: ConversationIndex | None = None,
    ) -> None:
        self.current = conversation
        self.explicit = explicit
        self._service = service
        self._index = index if index is not None else (service.index if service else None)
        self.on_move: Callable[[Conversation, Conversation], Awaitable[None]] | None = None
        self._spawn: Callable[[Coroutine[Any, Any, None], str], None] | None = None

    @property
    def id(self) -> str:
        return self.current.id

    @property
    def session_key(self) -> str:
        return self.current.session_key

    @property
    def sealed(self) -> bool:
        """Se está eliminando o ya se eliminó."""
        return self._index is not None and self.current.session_key in self._index.sealed

    def bind(self, spawn: Callable[[Coroutine[Any, Any, None], str], None]) -> None:
        """Dónde lanzar las escrituras en segundo plano (`_spawn_background` del bridge)."""
        self._spawn = spawn

    def id_for_key(self, session_key: str) -> str | None:
        """La conversación de una `sessionKey` (la de un push); None si no se conoce."""
        if session_key == self.current.session_key:
            return self.current.id
        conv = self._index.get(session_key) if self._index is not None else None
        return conv.id if conv is not None else None

    async def refresh(self) -> None:
        """Pasa a la conversación por defecto de hoy si el día cambió o la actual se elimina. Nunca lanza Exception:
        sin BD el turno sigue en la conversación actual."""
        conv = self.current
        if self.explicit or conv.kind != "default" or self._service is None:
            return
        try:
            today = await self._service.today(conv.client_id)
            if conv.day == today and not self.sealed:
                return
            new = await self._service.default_for(conv.client_id, conv.agent, today)
        except Exception as e:  # noqa: BLE001 — frontera: el turno sigue en la conversación actual
            logger.warning(
                f"[{conv.client_id}] Cambio de día de la conversación fallido "
                f"({describe_error(e)}); el turno sigue en {conv.id}."
            )
            return
        if new.id == conv.id:
            return
        self.current = new
        logger.info(f"[{conv.client_id}] Conversación del día: {conv.id} -> {new.id}")
        if self.on_move is not None:
            await self.on_move(conv, new)

    def note_turn(self, conversation_id: str | None) -> None:
        """Cuenta un turno de `conversation_id` en la BD, en segundo plano."""
        if conversation_id is None or self._service is None or self._spawn is None:
            return
        self._spawn(note_turn_safely(self._service, conversation_id), "conversation_turn")


async def note_turn_safely(service: ConversationService, conversation_id: str) -> None:
    """`service.note_turn`, sin lanzar Exception: un contador no rompe un turno."""
    try:
        await service.note_turn(conversation_id)
    except Exception as e:  # noqa: BLE001 — frontera: el contador nunca rompe el turno
        logger.warning(f"No se pudo anotar el turno de {conversation_id} ({describe_error(e)})")
