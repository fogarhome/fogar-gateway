"""Lo que el control de la casa guarda en la BD (I3, #464): el ajuste por entidad y el registro
de acciones. Todo síncrono sobre `get_engine()`; las rutas lo llaman con `asyncio.to_thread`.

El `entity_id` es contenido de HA: aquí se guarda a propósito (es configuración y registro),
pero nunca va a un log a INFO o más. El registro no lleva parámetros."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast, get_args

from sqlalchemy import CursorResult, delete
from sqlmodel import Session, col, select

from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import (
    ClientRecord,
    HaEntityPolicyRecord,
    HomeActionRecord,
    UserRecord,
)
from fogar_gateway.services.ha.policy import Everyday, Mode, Setting

logger = logging.getLogger(__name__)

# Retención del registro: lo que llegue antes.
ACTIONS_KEEP_DAYS = 90
ACTIONS_KEEP_ROWS = 10_000

_MODES: frozenset[str] = frozenset(get_args(Mode))

# Quién hizo algo: la máquina (`X-Admin-Token`) o un aparato. Se guarda aparte de `client_id`,
# que una FK `SET NULL` vacía al borrar a la persona: sin esto, lo que hizo alguien ya borrado
# parecería de la máquina.
Actor = Literal["machine", "device"]
_ACTORS: frozenset[str] = frozenset(get_args(Actor))


def _checked_actor(actor: str) -> str:
    if actor not in _ACTORS:
        raise ValueError("actor")
    return actor


def _aware(value: datetime) -> datetime:
    """SQLite devuelve las fechas sin zona; se guardan en UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _who(record_id: str | None, name: str | None) -> dict[str, str] | None:
    """`{id, name}` de un aparato o una persona; None = no lo hay (la máquina) o ya no existe.
    Cuál de los dos lo dice `actor`."""
    if record_id is None or name is None:
        return None
    return {"id": record_id, "name": name}


def overrides(home_id: str) -> dict[str, Setting]:
    """`entity_id` → ajuste, para la política. Un modo que este código no conoce (una versión
    posterior, una BD tocada a mano) cuenta como `blocked`: un ajuste que restringe nunca se
    convierte en «sin restricción» (falla cerrado)."""
    with Session(get_engine()) as session:
        rows = session.exec(
            select(
                HaEntityPolicyRecord.entity_id,
                HaEntityPolicyRecord.mode,
                HaEntityPolicyRecord.registry_id,
            ).where(HaEntityPolicyRecord.home_id == home_id)
        ).all()
    result: dict[str, Setting] = {
        entity_id: Everyday(registry_id) if mode == "everyday"
        else "all_delicate" if mode == "all_delicate" else "blocked"
        for entity_id, mode, registry_id in rows
    }
    unknown = sum(1 for _, mode, _ in rows if mode not in _MODES)
    if unknown:
        # Sin `entity_id` ni el valor: es contenido de HA y de la BD.
        logger.warning("ha: ajustes con un modo desconocido, tratados como bloqueados n=%d", unknown)
    return result


def set_override(
    home_id: str,
    entity_id: str,
    mode: Mode,
    actor: Actor,
    by_client_id: str | None,
    on_write: Callable[[Session], None] | None = None,
    *,
    registry_id: str | None = None,
) -> None:
    """Pone o reemplaza el ajuste de una entidad. `actor` dice quién (`machine` o `device`);
    `by_client_id` es None para la máquina. `on_write(session)` escribe la fila de auditoría en la
    misma transacción. `registry_id` es el de la entidad en HA, solo para `everyday`: sin él, no vale."""
    actor_value = _checked_actor(actor)
    with Session(get_engine()) as session:
        record = session.get(HaEntityPolicyRecord, (home_id, entity_id))
        if record is None:
            record = HaEntityPolicyRecord(
                home_id=home_id, entity_id=entity_id, mode=mode, updated_by_actor=actor_value
            )
        record.mode = mode
        record.registry_id = registry_id
        record.updated_at = datetime.now(UTC)
        record.updated_by_actor = actor_value
        record.updated_by_client_id = by_client_id
        session.add(record)
        if on_write is not None:
            on_write(session)
        session.commit()


def delete_override(
    home_id: str, entity_id: str, on_write: Callable[[Session], None] | None = None
) -> bool:
    """Quita el ajuste (vuelve a mandar el catálogo). False si no lo había."""
    with Session(get_engine()) as session:
        record = session.get(HaEntityPolicyRecord, (home_id, entity_id))
        if record is None:
            return False
        session.delete(record)
        if on_write is not None:
            on_write(session)
        session.commit()
        return True


def list_overrides(home_id: str) -> list[dict[str, Any]]:
    """Los ajustes del hogar por `entity_id`, con quién puso cada uno: `updated_by_actor` y,
    si fue un aparato que sigue existiendo, `updated_by`."""
    with Session(get_engine()) as session:
        rows = session.exec(
            select(HaEntityPolicyRecord, ClientRecord.name)
            .join(
                ClientRecord,
                col(ClientRecord.id) == col(HaEntityPolicyRecord.updated_by_client_id),
                isouter=True,
            )
            .where(HaEntityPolicyRecord.home_id == home_id)
            .order_by(col(HaEntityPolicyRecord.entity_id))
        ).all()
        return [
            {
                "entity_id": record.entity_id,
                "mode": record.mode,
                "updated_at": _aware(record.updated_at),
                "updated_by_actor": record.updated_by_actor,
                "updated_by": _who(record.updated_by_client_id, name),
            }
            for record, name in rows
        ]


def record_action(
    home_id: str,
    actor: Actor,
    client_id: str | None,
    user_id: str | None,
    entity_id: str,
    action: str,
    outcome: str,
    reason: str | None,
) -> None:
    """Apunta una orden que llegó a la política. `actor` dice quién (`machine` o `device`);
    `client_id` y `user_id` son None para la máquina."""
    actor_value = _checked_actor(actor)
    with Session(get_engine()) as session:
        session.add(HomeActionRecord(
            home_id=home_id, actor=actor_value, client_id=client_id, user_id=user_id,
            entity_id=entity_id, action=action, outcome=outcome, reason=reason,
        ))
        session.commit()


def list_actions(home_id: str, before: int | None, limit: int) -> list[dict[str, Any]]:
    """El registro del hogar, lo más reciente primero (`id` descendente); `before` = solo las
    de `id` menor (la página siguiente)."""
    query = (
        select(HomeActionRecord, ClientRecord.name, UserRecord.display_name)
        .join(ClientRecord, col(ClientRecord.id) == col(HomeActionRecord.client_id), isouter=True)
        .join(UserRecord, col(UserRecord.id) == col(HomeActionRecord.user_id), isouter=True)
        .where(HomeActionRecord.home_id == home_id)
    )
    if before is not None:
        query = query.where(col(HomeActionRecord.id) < before)
    with Session(get_engine()) as session:
        rows = session.exec(query.order_by(col(HomeActionRecord.id).desc()).limit(limit)).all()
        return [
            {
                "id": record.id,
                "at": _aware(record.at),
                "actor": record.actor,
                "entity_id": record.entity_id,
                "action": record.action,
                "outcome": record.outcome,
                "reason": record.reason,
                "device": _who(record.client_id, device),
                "user": _who(record.user_id, user),
            }
            for record, device, user in rows
        ]


def _deleted(session: Session, condition: Any) -> int:
    result = session.execute(delete(HomeActionRecord).where(condition))
    return cast("CursorResult[Any]", result).rowcount


def prune(now: datetime) -> int:
    """Poda el registro: fuera lo de más de `ACTIONS_KEEP_DAYS` y, de lo que quede, lo que pase
    de `ACTIONS_KEEP_ROWS` (los más viejos). Devuelve cuántas filas borró."""
    cutoff = _aware(now).astimezone(UTC) - timedelta(days=ACTIONS_KEEP_DAYS)
    with Session(get_engine()) as session:
        removed = _deleted(session, col(HomeActionRecord.at) < cutoff)
        # El id más alto que ya no cabe: todo lo de ahí hacia abajo sobra.
        overflow = session.execute(
            select(col(HomeActionRecord.id))
            .order_by(col(HomeActionRecord.id).desc())
            .offset(ACTIONS_KEEP_ROWS)
            .limit(1)
        ).scalar()
        if overflow is not None:
            removed += _deleted(session, col(HomeActionRecord.id) <= overflow)
        session.commit()
    return removed
