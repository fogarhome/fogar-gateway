"""La baja de personas y agentes: dejan de entrar o contestar al momento, se pueden recuperar durante
`KEEP` y ese día se borra lo suyo, también en OpenClaw.

Una persona de baja sigue siendo su fila, desactivada y con `purge_at`: así su nombre queda reservado y se
sabe de quién es lo que se guarda. Su agente propio se va con ella, con la misma fecha. De OpenClaw,
`AgentSetup` quita la entrada del agente y la vuelve a poner si se recupera. Recuperar solo vale antes de
`purge_at` y borrar solo después: nunca compiten."""

import asyncio
import json
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlmodel import Session, col, func, select

from fogar_gateway.core.config import settings
from fogar_gateway.db.database import get_engine, write_lock
from fogar_gateway.db.models import (
    DEFAULT_HOME_ID,
    ClientRecord,
    ConversationRecord,
    HomeRecord,
    MembershipRecord,
    PersonalAgentRecord,
    UserRecord,
)
from fogar_gateway.services.agent_setup import WORKSPACE_CHANGED, AgentSetup, system_actor
from fogar_gateway.services.approvals import Approvals
from fogar_gateway.services.audit import add_audit
from fogar_gateway.services.authz import Decision
from fogar_gateway.services.channel import ChannelHub
from fogar_gateway.services.conversation_deletion import ConversationDeletion
from fogar_gateway.services.conversations import Conversation, ConversationService, TitleCache
from fogar_gateway.services.db_client import person_agents
from fogar_gateway.services.events import EventHub
from fogar_gateway.services.notify_device import clear_notify_device
from fogar_gateway.services.personal_agents import (
    NAME_TAKEN,
    PENDING,
    PURGED,
    REMOVING,
    of_person,
    only_a_name,
)
from fogar_gateway.services.reconnection import describe_error

logger = logging.getLogger(__name__)

KEEP: Final = timedelta(days=30)
PURGE_EVERY_S: Final = 3600.0
FIRST_PURGE_S: Final = 60.0  # OpenClaw recién arrancado aún no responde
PURGED_ACTION: Final = "home.users.purge"  # en la auditoría: nadie lo pide ese día
_MAX_QUEUED: Final = 50  # mensajes en cola que se paran en un chat


def now() -> datetime:
    return datetime.now(UTC)


# -- la baja ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Stays:
    """Por qué un agente no se puede eliminar aún, y de quién (o de qué aparato) es el único."""

    reason: str  # agent_of_home | agent_default | agent_only_of_person | agent_only_of_device
    name: str | None = None


def leave(row: PersonalAgentRecord, purge_at: datetime) -> None:
    row.purge_at = purge_at
    if row.reason != NAME_TAKEN:
        row.state, row.reason = PENDING, REMOVING


def come_back(row: PersonalAgentRecord) -> None:
    """`AgentSetup` lo vuelve a poner, cerrado y con su carpeta, y hasta comprobarlo no habla."""
    row.purge_at = None
    if row.reason != NAME_TAKEN:
        row.reason = None


def agents_of(m: MembershipRecord) -> list[str] | None:
    try:
        return person_agents(m)
    except ValueError:
        return []


def device_agents(device: ClientRecord) -> list[str] | None:
    """Los de su lista; None sin lista. Una ilegible no concede ninguno."""
    if device.allowed_agents is None:
        return None
    try:
        return [str(a).lower() for a in json.loads(device.allowed_agents) or []]
    except (ValueError, TypeError):
        return []


def leaving(session: Session) -> set[str]:
    return set(session.exec(
        select(PersonalAgentRecord.agent_id).where(col(PersonalAgentRecord.purge_at).is_not(None))
    ).all())


def _others(agents: list[str] | None, agent_id: str, gone: set[str]) -> list[str] | None:
    return None if agents is None else [a for a in agents if a != agent_id and a not in gone]


def _devices(session: Session) -> list[ClientRecord]:
    return list(session.exec(select(ClientRecord).where(col(ClientRecord.retired_at).is_(None))).all())


def why_it_stays(session: Session, agent_id: str, openclaw_default: str | None) -> Stays | None:
    """Lo que hay que cambiar antes de eliminarlo; None si se puede."""
    home = session.get(HomeRecord, DEFAULT_HOME_ID)
    if agent_id in {((home.agent if home else None) or "").lower(), (settings.DEFAULT_AGENT or "").lower()}:
        return Stays("agent_of_home")
    if agent_id == (openclaw_default or "").lower():
        return Stays("agent_default")
    gone = leaving(session)
    people: dict[str, list[str] | None] = {}
    for user, m in session.exec(
        select(UserRecord, MembershipRecord)
        .join(MembershipRecord, col(MembershipRecord.user_id) == col(UserRecord.id))
        .where(col(UserRecord.purge_at).is_(None))
    ).all():
        agents = agents_of(m)
        people[user.id] = agents
        if agents is not None and agent_id in agents and not _others(agents, agent_id, gone):
            return Stays("agent_only_of_person", user.display_name)
    for device in _devices(session):
        agents, theirs = device_agents(device), people.get(device.user_id or "")
        if agents is not None and theirs is not None:  # al personal le valen los que además tiene su persona
            agents = [a for a in agents if a in theirs]
        if agents is not None and agent_id in agents and not _others(agents, agent_id, gone):
            return Stays("agent_only_of_device", device.name)
    return None


def move_off(session: Session, agent_id: str) -> None:
    """A quien atendía pasa a atenderlo otro de los que ya tiene; las listas no cambian, por si vuelve."""
    gone = leaving(session) | {agent_id}
    for m in session.exec(select(MembershipRecord)).all():
        if (m.agent or "").lower() == agent_id:
            left = _others(agents_of(m), agent_id, gone)
            own = of_person(session, m.user_id)
            m.agent = own.agent_id if own is not None and own.agent_id in (left or ()) else next(iter(left or ()), None)
            session.add(m)
    for device in _devices(session):
        if (device.default_agent or "").lower() == agent_id:
            device.default_agent = next(iter(_others(device_agents(device), agent_id, gone) or ()), None)
            session.add(device)


async def stop_turns(
    hub: ChannelHub, approvals: Approvals, whole: Callable[[Conversation], bool], devices: frozenset[str] = frozenset(),
) -> None:
    """Para lo que está en marcha: todo lo de los chats `whole` (también lo que espera en la cola y sus
    aprobaciones) y, en los demás, lo que pidió uno de `devices`."""
    for channel in list(hub.channels()):
        if whole(channel.conversation):
            approvals.close_conversation(channel.conversation)
            await channel.cancel("cancelled")
            for _ in range(_MAX_QUEUED):
                if not await channel.cancel_head("cancelled"):
                    break
        else:
            for message in channel.pending_messages():
                if message.by_client_id in devices:
                    await channel.withdraw(message.id)
            if (turn := channel.current_turn) is not None and turn.by_client_id in devices:
                await channel.cancel("cancelled", expected=turn)


# -- el borrado, pasado el plazo -------------------------------------------------------


class Departures:
    """El repaso de cada hora (`app.state.departures`). Lo que OpenClaw no confirma se queda para el
    siguiente: nunca se borra la fila de quien aún tiene algo allí."""

    def __init__(
        self, setup: Callable[[], AgentSetup], deletion: ConversationDeletion, conversations: ConversationService,
        events: EventHub, titles: TitleCache,
    ) -> None:
        self._setup = setup
        self._deletion = deletion
        self._conversations = conversations
        self._events = events
        self._titles = titles

    async def run(self) -> None:
        await asyncio.sleep(FIRST_PURGE_S)
        while True:
            try:
                await self.sweep()
            except Exception as e:  # noqa: BLE001 — frontera: tarea de fondo; se reintenta en la siguiente
                logger.error("bajas: el repaso falló (%s)", describe_error(e))
            await asyncio.sleep(PURGE_EVERY_S)

    async def sweep(self) -> None:
        for row in await asyncio.to_thread(_due_agents):
            await self._each(self._purge_agent(row))
        for user_id in await asyncio.to_thread(_due_people):
            await self._each(self._purge_person(user_id))

    async def _each(self, purge: Coroutine[Any, Any, None]) -> None:
        try:
            await purge
        except Exception as e:  # noqa: BLE001 — frontera: uno que falla no impide borrar a los demás
            logger.error("bajas: un borrado falló (%s)", describe_error(e))

    async def _purge_agent(self, row: PersonalAgentRecord) -> None:
        if row.reason == WORKSPACE_CHANGED:
            # Con otro agente en su sitio, en OpenClaw no se toca nada: solo se va lo de Fogar.
            logger.warning("agente %s: hay otro en su sitio; su carpeta se queda en el servidor", row.agent_id)
        elif not await self._setup().erase(row):
            return
        await self._forget_agent(row)

    async def _forget_agent(self, row: PersonalAgentRecord) -> None:
        if not only_a_name(row):  # si no, esos chats son del agente de otro que ya tenía ese nombre
            for c in await asyncio.to_thread(_conversations, func.lower(ConversationRecord.agent) == row.agent_id):
                await self._conversations.delete(c)
                self._titles.deleted(c.session_key)
                self._events.publish_conversation("conversation_deleted", c)
        await asyncio.to_thread(_burn, row.agent_id)
        logger.info("agente %s borrado", row.agent_id)

    async def _purge_person(self, user_id: str) -> None:
        if await asyncio.to_thread(_has_agent, user_id):
            return  # su agente, antes

        async def recorded() -> None: ...

        for c in await asyncio.to_thread(_conversations, ConversationRecord.owner_user_id == user_id):
            failure = await self._deletion.delete(c, recorded)
            if failure is not None:
                logger.warning("persona de baja id=%s: aún sin borrar (%s)", user_id, failure)
                return
        await asyncio.to_thread(_erase_person, user_id)
        await self._conversations.load()  # el índice ya no debe ver las que se fueron
        logger.info("persona de baja id=%s borrada", user_id)


def _due_agents() -> list[PersonalAgentRecord]:
    with Session(get_engine()) as session:
        rows = session.exec(select(PersonalAgentRecord).where(col(PersonalAgentRecord.purge_at) <= now())).all()
        session.expunge_all()
        return list(rows)


def _due_people() -> list[str]:
    with Session(get_engine()) as session:
        return list(session.exec(select(UserRecord.id).where(col(UserRecord.purge_at) <= now())).all())


def _has_agent(user_id: str) -> bool:
    with Session(get_engine()) as session:
        return session.exec(select(PersonalAgentRecord).where(PersonalAgentRecord.user_id == user_id)).first() is not None


def _conversations(where: object) -> list[Conversation]:
    with Session(get_engine()) as session:
        rows = session.exec(select(ConversationRecord).where(where)).all()  # type: ignore[arg-type]
        return [Conversation.from_record(r) for r in rows]


def _burn(agent_id: str) -> None:
    """Ya no lo nombra nadie, y su id no se vuelve a usar: OpenClaw no lo admite otra vez."""
    with Session(get_engine()) as session:
        write_lock(session)
        row = session.get_one(PersonalAgentRecord, agent_id)
        if only_a_name(row):
            session.delete(row)
            session.commit()
            return
        for m in session.exec(select(MembershipRecord)).all():
            agents = agents_of(m) if m.allowed_agents is not None else None
            if agents is not None and agent_id in agents:
                m.allowed_agents = json.dumps([a for a in agents if a != agent_id])
            if (m.agent or "").lower() == agent_id:
                m.agent = None
            session.add(m)
        for device in session.exec(select(ClientRecord)).all():
            agents = device_agents(device)
            if agents is not None and agent_id in agents:
                device.allowed_agents = json.dumps([a for a in agents if a != agent_id])
            if (device.default_agent or "").lower() == agent_id:
                device.default_agent = None
            session.add(device)
        row.user_id, row.shared, row.name, row.model, row.tools = None, False, None, None, None
        row.state, row.reason, row.workspace, row.purge_at = PENDING, PURGED, None, None
        session.add(row)
        session.commit()


def _erase_person(user_id: str) -> None:
    with Session(get_engine()) as session:
        write_lock(session)
        user = session.get(UserRecord, user_id)
        if user is None:
            return
        for device_id in session.exec(select(ClientRecord.id).where(ClientRecord.user_id == user_id)).all():
            clear_notify_device(session, device_id)  # la FK ya lo pondría a NULL; así no depende del PRAGMA
        add_audit(session, system_actor(), Decision("allow", None, "manage", PURGED_ACTION),
                  resource_type="person", resource_id=user_id)
        # ON DELETE CASCADE: sus conversaciones privadas, su pertenencia y sus dispositivos.
        session.delete(user)
        session.commit()
