"""Los agentes que creó Fogar (`personal_agents`), de una persona o comunes: de quién es cada uno, qué
puede usar y quién no puede usarlo.

La regla se aplica en `db_client._lookup`, por donde pasan todos los aparatos y `/v1`."""

import re
from collections.abc import Collection
from datetime import datetime
from fnmatch import fnmatchcase

from sqlmodel import Session, col, func, select

from fogar_gateway.core.config import settings
from fogar_gateway.core.session_key import AGENT_ID_PATTERN
from fogar_gateway.db.models import (
    ClientRecord,
    ConversationRecord,
    HomeRecord,
    MembershipRecord,
    PersonalAgentRecord,
)
from fogar_gateway.services.openclaw.closed_agents import ALL_GROUPS, GROUPS, Groups

PENDING = "pending"
READY = "ready"
NAME_TAKEN = "name_taken"  # OpenClaw ya tenía uno con ese nombre: no es de Fogar
NO_ADMIN = "no_admin"  # OpenClaw no deja a Fogar cambiar su configuración
REMOVING = "removing"  # eliminado: falta quitarlo de OpenClaw
REMOVED = "removed"  # ya no está en OpenClaw; su carpeta y sus conversaciones siguen hasta `purge_at`
ERASING = "erasing"  # pasado su plazo: el borrado en OpenClaw ya empezó
PURGED = "purged"  # borrado del todo: solo queda el id, que OpenClaw no deja reutilizar


class AgentTaken(ValueError):
    """Ese id ya es de alguien o ya se usa en Fogar: nunca se adopta un agente ajeno."""


def only_a_name(row: PersonalAgentRecord) -> bool:
    """Reservado, pero Fogar nunca llegó a crearlo: si OpenClaw tiene uno así, es de quien ya lo usaba, y
    reservarlo no se lo quita a nadie."""
    return row.state == PENDING and (row.workspace is None or row.reason == NAME_TAKEN)


def groups_of(row: PersonalAgentRecord) -> Groups:
    """Lo que puede usar. Uno que este código no conoce no cuenta: no estará cerrado como se espera."""
    if row.tools is None:
        return ALL_GROUPS
    stored = row.tools.split(",")
    return tuple(g for g in GROUPS if g in stored)


def may_use_tool(session: Session, agent_id: str, tool: str) -> bool:
    """Lo que cierra OpenClaw, mirado también al servir una herramienta: uno de Fogar solo usa sus grupos
    y solo si está listo (un run que seguía al quitarle «casa» no la toca). Uno que Fogar no gestiona
    (o que nunca llegó a crear), lo que diga OpenClaw."""
    row = session.get(PersonalAgentRecord, agent_id.lower())
    if row is None or only_a_name(row):
        return True
    return row.state == READY and any(fnmatchcase(tool, p) for g in groups_of(row) for p in GROUPS[g])


def stored_groups(groups: Collection[str]) -> str:
    return ",".join(g for g in GROUPS if g in groups)


def foreign_and_waiting(session: Session, user_id: str | None) -> tuple[frozenset[str], bool]:
    """Los agentes de Fogar que `user_id` no puede usar (None = un aparato del hogar), que son los propios
    de otros y los comunes sin comprobar, y si espera al suyo: tiene alguno reservado y ninguno listo."""
    rows = session.exec(select(PersonalAgentRecord)).all()
    # Comparado aquí y no en SQL: una fila sin dueño es de nadie, no de quien no tiene persona.
    mine = [r for r in rows if user_id is not None and r.user_id == user_id and r.purge_at is None]

    def denied(r: PersonalAgentRecord) -> bool:
        if r.shared:
            # Quien tiene uno propio va sin terminal con todos: tampoco uno ajeno que ya tenía ese nombre.
            return r.state != READY and (bool(mine) or not only_a_name(r))
        return r not in mine and not only_a_name(r)

    return (
        frozenset(r.agent_id for r in rows if denied(r)),
        bool(mine) and all(r.state != READY for r in mine),
    )


def not_ready(session: Session, user_id: str | None) -> frozenset[str]:
    """Los que `user_id` tendrá cuando estén listos: el suyo y los comunes sin comprobar. Solo dice si
    merece la pena volver a intentarlo; no da permiso para nada."""
    return frozenset(
        r.agent_id for r in session.exec(select(PersonalAgentRecord)).all()
        if r.state != READY and r.reason != NAME_TAKEN and r.purge_at is None and (r.shared or (user_id is not None and r.user_id == user_id))
    )


def of_others(session: Session, user_id: str | None) -> frozenset[str]:
    """Los propios de otra persona: no se le pueden asignar a `user_id`."""
    return frozenset(
        r.agent_id for r in session.exec(select(PersonalAgentRecord)).all()
        if not r.shared and not only_a_name(r) and (user_id is None or r.user_id != user_id)
    )


def common_ids(session: Session) -> frozenset[str]:
    return frozenset(session.exec(
        select(PersonalAgentRecord.agent_id).where(col(PersonalAgentRecord.shared).is_(True))
    ).all())


def of_person(
    session: Session, user_id: str, purge_at: datetime | None = None
) -> PersonalAgentRecord | None:
    """El suyo; uno eliminado no cuenta, salvo que se pida el que se va en esa fecha."""
    return session.exec(
        select(PersonalAgentRecord)
        .where(PersonalAgentRecord.user_id == user_id, col(PersonalAgentRecord.purge_at) == purge_at)
        .order_by(col(PersonalAgentRecord.created_at))
    ).first()


def id_for(session: Session, username: str) -> str:
    """El nombre de usuario admite puntos y un id de agente no. Si ese id ya se borró del todo, el
    siguiente (`joan-2`)."""
    base = re.sub(r"[^a-z0-9_-]", "-", username.lower())
    burned = set(session.exec(
        select(PersonalAgentRecord.agent_id).where(PersonalAgentRecord.reason == PURGED)
    ).all())
    return next(i for i in (base, *(f"{base}-{n}" for n in range(2, len(burned) + 3))) if i not in burned)


def reserve(
    session: Session, agent_id: str, user_id: str | None, model: str | None = None, *, free: bool = False,
    name: str | None = None, tools: Collection[str] = ALL_GROUPS,
) -> PersonalAgentRecord:
    """Reserva `agent_id` para `user_id` (None = común), sin listo aún. Quien llama tiene la escritura tomada, lo hace en
    la misma transacción que el alta de la persona, después de ella y antes de su pertenencia (que ya lo
    nombra: contaría como usado), y mira aparte que OpenClaw no lo tenga. `free`: lo ha mirado, y
    entonces se suelta el nombre que dejó una persona borrada."""
    if not re.fullmatch(AGENT_ID_PATTERN, agent_id) or agent_id != agent_id.lower():
        raise ValueError("invalid agent id")
    old = session.get(PersonalAgentRecord, agent_id)
    if (
        old is not None and old.user_id is None and free and old.reason != PURGED and old.purge_at is None
        and (not old.shared or old.reason == NAME_TAKEN)
    ):
        session.delete(old)
        session.flush()
        old = None
    if old is not None or _in_use(session, agent_id):
        raise AgentTaken(agent_id)
    row = PersonalAgentRecord(
        agent_id=agent_id, user_id=user_id, shared=user_id is None, model=model, name=name,
        tools=stored_groups(tools),
    )
    session.add(row)
    session.flush()
    return row


def _in_use(session: Session, agent_id: str) -> bool:
    """¿Lo nombra ya algo de Fogar? Así ninguna conversación común es nunca de un agente propio."""
    if agent_id == (settings.DEFAULT_AGENT or "").lower():
        return True
    exact = (
        HomeRecord.agent, MembershipRecord.agent, ClientRecord.default_agent, ConversationRecord.agent,
    )
    if any(session.exec(select(c).where(func.lower(c) == agent_id).limit(1)).first() for c in exact):
        return True
    # Las listas son JSON y alguna puede estar rota: se busca el id entre comillas.
    return any(
        session.exec(select(c).where(func.lower(col(c)).contains(f'"{agent_id}"', autoescape=True)).limit(1)).first()
        for c in (MembershipRecord.allowed_agents, ClientRecord.allowed_agents)
    )
