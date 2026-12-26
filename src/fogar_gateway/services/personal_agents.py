"""Los agentes de una sola persona (`personal_agents`): de quién es cada uno y quién no puede usarlo.

La regla se aplica en `db_client._lookup`, por donde pasan todos los aparatos y `/v1`."""

import re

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

PENDING = "pending"
READY = "ready"
NAME_TAKEN = "name_taken"  # OpenClaw ya tenía uno con ese nombre: no es de Fogar
NO_ADMIN = "no_admin"  # OpenClaw no deja a Fogar cambiar su configuración


class AgentTaken(ValueError):
    """Ese id ya es de alguien o ya se usa en Fogar: nunca se adopta un agente ajeno."""


def only_a_name(row: PersonalAgentRecord) -> bool:
    """Reservado, pero Fogar nunca llegó a crearlo: si OpenClaw tiene uno así, es de quien ya lo usaba, y
    reservarlo no se lo quita a nadie."""
    return row.state == PENDING and (row.workspace is None or row.reason == NAME_TAKEN)


def foreign_and_waiting(session: Session, user_id: str | None) -> tuple[frozenset[str], bool]:
    """Los agentes propios que `user_id` no puede usar (None = un aparato del hogar: ninguno es suyo) y
    si espera al suyo: tiene alguno reservado y ninguno listo."""
    rows = session.exec(select(PersonalAgentRecord)).all()
    # Comparado aquí y no en SQL: una fila sin dueño es de nadie, no de quien no tiene persona.
    mine = [r for r in rows if user_id is not None and r.user_id == user_id]
    return (
        frozenset(r.agent_id for r in rows if r not in mine and not only_a_name(r)),
        bool(mine) and all(r.state != READY for r in mine),
    )


def of_person(session: Session, user_id: str) -> PersonalAgentRecord | None:
    return session.exec(
        select(PersonalAgentRecord).where(PersonalAgentRecord.user_id == user_id)
        .order_by(col(PersonalAgentRecord.created_at))
    ).first()


def id_for(username: str) -> str:
    """El nombre de usuario admite puntos y un id de agente no."""
    return re.sub(r"[^a-z0-9_-]", "-", username.lower())


def reserve(
    session: Session, agent_id: str, user_id: str, model: str | None = None, *, free: bool = False
) -> PersonalAgentRecord:
    """Reserva `agent_id` para `user_id`, sin listo aún. Quien llama tiene la escritura tomada, lo hace en
    la misma transacción que el alta de la persona, después de ella y antes de su pertenencia (que ya lo
    nombra: contaría como usado), y mira aparte que OpenClaw no lo tenga. `free`: lo ha mirado, y
    entonces se suelta el nombre que dejó una persona borrada."""
    if not re.fullmatch(AGENT_ID_PATTERN, agent_id) or agent_id != agent_id.lower():
        raise ValueError("invalid agent id")
    old = session.get(PersonalAgentRecord, agent_id)
    if old is not None and old.user_id is None and free:
        session.delete(old)
        session.flush()
        old = None
    if old is not None or _in_use(session, agent_id):
        raise AgentTaken(agent_id)
    row = PersonalAgentRecord(agent_id=agent_id, user_id=user_id, model=model)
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
