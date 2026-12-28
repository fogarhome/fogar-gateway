"""Lo que las herramientas de los aparatos guardan en la BD (#480): el registro de llamadas y
los perfiles personales. Todo síncrono sobre `get_engine()`; las rutas lo llaman con
`asyncio.to_thread`. El registro no lleva argumentos ni resultados; los `label` de los perfiles
son de la casa y nunca van a un log a INFO o más."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, delete, exists, func, insert, literal, update
from sqlalchemy import select as sa_select
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import (
    DEFAULT_HOME_ID,
    ClientRecord,
    DeviceProfileRecord,
    DisabledToolRecord,
    MembershipRecord,
    ToolCallRecord,
    ToolFamilyRecord,
    UserRecord,
)
from fogar_gateway.services import personal_agents
from fogar_gateway.services.audit import foreign_conversations
from fogar_gateway.services.authz import ACTIONS, Actor, Resource, safe_authorize
from fogar_gateway.services.db_client import effective_scopes
from fogar_gateway.services.ha.rules import HouseRules
from fogar_gateway.services.roles import (
    custom_actions,
    custom_permissions,
    house_rules_of,
    household_actions,
)
from fogar_gateway.services.scopes import ADMIN_ROLES, MEMBER, Role
from fogar_gateway.services.tools.catalog import HOUSEHOLD_FAMILIES, DeviceProfile, GatewayProvider

# Retención del registro: lo que llegue antes.
CALLS_KEEP_DAYS = 90
CALLS_KEEP_ROWS = 10_000


class ProfileNotFound(Exception):
    """El aparato no tiene ese perfil."""


class ProfileConflict(Exception):
    """La persona ya tiene otro perfil de la misma familia en ese aparato."""


class InvalidUser(Exception):
    """La persona no existe, está de baja o no es del hogar del aparato."""


def _aware(value: datetime) -> datetime:
    """SQLite devuelve las fechas sin zona; se guardan en UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _who(record_id: str | None, name: str | None) -> dict[str, str] | None:
    """`{id, name}` de un aparato o una persona; None = no lo hay o ya no existe."""
    if record_id is None or name is None:
        return None
    return {"id": record_id, "name": name}


# A gateway tool's call is recorded with the provider `gateway`, which is no device row (client ids
# are UUIDs; `create_client_record` refuses the literal): it shows as the gateway, not as a gone device.
_GATEWAY_WHO = {"id": GatewayProvider.id, "name": "Gateway"}


def _family(profile_id: str) -> str:
    """La familia de un perfil: el prefijo antes de `:` (todo el id si no lo tiene)."""
    return profile_id.partition(":")[0]


# --- identidad del turno -----------------------------------------------------------------


def turn_identity(
    home_id: str, owner_user_id: str, origin_client_id: str
) -> tuple[Role, frozenset[str]] | None:
    """Lo que se lee EN LA LLAMADA para el `Actor` de un turno en una conversación privada: el rol
    de su dueño hoy y los scopes efectivos del aparato que originó el turno. None si el dueño ya
    no está activo o no es del hogar. Un aparato de origen que ya no existe o está inactivo no
    tiene scopes (nunca de más), como el personal de otra persona; un rol que no es uno de los
    tres es `member`."""
    with Session(get_engine()) as s:
        user = s.get(UserRecord, owner_user_id)
        membership = s.get(MembershipRecord, (owner_user_id, home_id))
        if user is None or not user.is_active or membership is None:
            return None
        origin = s.get(ClientRecord, origin_client_id)
        scopes: frozenset[str] = frozenset()
        # Un aparato personal solo vale si es del propio dueño (ya comprobado activo arriba): el
        # de otra persona no presta sus scopes a una conversación ajena. Uno del hogar, sí.
        if (
            origin is not None and origin.is_active and origin.home_id == home_id
            and origin.user_id in (None, owner_user_id)
        ):
            origin_membership = (
                s.get(MembershipRecord, (origin.user_id, origin.home_id)) if origin.user_id else None
            )
            scopes = effective_scopes(
                origin, origin_membership, custom_permissions(s, origin_membership)
            )
        role: Role = membership.role if membership.role in ADMIN_ROLES else MEMBER
        return role, scopes


def actor_now(who: Actor) -> Actor | None:
    """`who` (quien aprobó hace un momento) con el rol y los permisos de AHORA; la máquina, tal cual. None
    si su aparato o su persona ya no pueden entrar."""
    if who.kind == "system":
        return who
    with Session(get_engine()) as s:
        device = s.get(ClientRecord, who.device_id)
        if device is None or not device.is_active or device.user_id != who.user_id:
            return None
        if who.user_id is None:
            return replace(
                who,
                scopes=effective_scopes(device, None, None),
                actions=household_actions(s, device.home_id),
                rules=house_rules_of(s, device.home_id, None),
            )
        user, membership = s.get(UserRecord, who.user_id), s.get(MembershipRecord, (who.user_id, device.home_id))
        if user is None or not user.is_active or membership is None:
            return None
        return replace(
            who, role=membership.role if membership.role in ADMIN_ROLES else MEMBER,
            scopes=effective_scopes(device, membership, custom_permissions(s, membership)),
            actions=custom_actions(s, membership), rules=house_rules_of(s, device.home_id, membership),
        )


def may_resolve_sensitive(client_id: str, conversation: Resource) -> bool:
    """Whether that client's person, with their role of NOW, may answer a high-risk approval in
    `conversation` (`approvals.resolve.sensitive`, as `POST /approvals/{id}` decides it): only then
    does an order of OpenClaw written in the chat leave (`ChannelHub.command_gate`). A household
    device (no person) or a retired client, never."""
    with Session(get_engine()) as s:
        device = s.get(ClientRecord, client_id)
        if device is None or device.user_id is None:
            return False
        user_id, home_id = device.user_id, device.home_id
    who = actor_now(Actor("person", MEMBER, home_id, user_id, client_id, frozenset(), "ws", "command"))
    return who is not None and safe_authorize(
        who, ACTIONS["approvals.resolve.sensitive"], conversation
    ).effect != "deny"


def speaker_actions(
    home_id: str, owner_user_id: str | None, origin_client_id: str | None, joined: Collection[str] = ()
) -> frozenset[str] | None:
    """Lo que el rol propio (o ajustado) de quien está detrás del turno le permite, para que el agente no
    haga por él lo que él no puede: el dueño de la conversación o, en una del hogar, la persona del
    aparato que originó el turno; sin persona (un aparato del hogar, o nadie: una tarea, un push), el
    rol Miembro tal como lo ajustó el hogar (`roles.household_actions`). `joined`: los aparatos de los
    mensajes que pueden haberse sumado a ese turno; vale lo que puedan todos a la vez. None = un rol de
    serie sin ajustar: lo de siempre. Una persona desactivada o borrada no puede nada (sus tareas siguen
    en OpenClaw)."""
    with Session(get_engine()) as s:
        def of(client_id: str | None) -> frozenset[str] | None:
            user_id = owner_user_id
            if user_id is None and client_id is not None:
                origin = s.get(ClientRecord, client_id)
                user_id = origin.user_id if origin is not None else None
            if user_id is None:
                return household_actions(s, home_id)
            user = s.get(UserRecord, user_id)
            if user is None or not user.is_active:
                return frozenset()
            return custom_actions(s, s.get(MembershipRecord, (user_id, home_id)))

        actions = of(origin_client_id)
        for client_id in set(joined) - {origin_client_id}:
            other = of(client_id)
            actions = other if actions is None else actions if other is None else actions & other
        return actions


def speaker_rules(home_id: str, owner_user_id: str | None) -> HouseRules | None:
    """Las reglas de la casa que valen en el turno: las del dueño de la conversación, con o sin él delante;
    en una del hogar, las del rol Miembro, hable quien hable."""
    with Session(get_engine()) as s:
        return house_rules_of(s, home_id, s.get(MembershipRecord, (owner_user_id, home_id)) if owner_user_id else None)


# --- registro de llamadas ---------------------------------------------------------------


def record_call(
    *,
    conversation_id: str | None,
    user_id: str | None,
    provider_client_id: str | None,
    tool: str,
    outcome: str,
    ms: int | None,
) -> None:
    with Session(get_engine()) as session:
        session.add(ToolCallRecord(
            conversation_id=conversation_id, user_id=user_id,
            provider_client_id=provider_client_id, tool=tool, outcome=outcome, ms=ms,
        ))
        session.commit()


def list_calls(viewer: Actor, before: int | None, limit: int) -> list[dict[str, Any]]:
    """El registro, lo más reciente primero (`id` descendente); `before` = solo las de `id`
    menor (la página siguiente). Con el nombre del aparato y de la persona si siguen ahí. Como en
    `/home/audit`, el id de la conversación privada de otra persona va enmascarado (`null` + `masked`)."""
    query = (
        select(ToolCallRecord, ClientRecord.name, UserRecord.display_name)
        .join(
            ClientRecord, col(ClientRecord.id) == col(ToolCallRecord.provider_client_id),
            isouter=True,
        )
        .join(UserRecord, col(UserRecord.id) == col(ToolCallRecord.user_id), isouter=True)
    )
    if before is not None:
        query = query.where(col(ToolCallRecord.id) < before)
    with Session(get_engine()) as session:
        rows = session.exec(query.order_by(col(ToolCallRecord.id).desc()).limit(limit)).all()
        foreign = foreign_conversations(
            session, viewer, {record.conversation_id for record, _, _ in rows if record.conversation_id}
        )
        return [
            {
                "id": record.id,
                "at": _aware(record.at),
                "conversation_id": None if foreign(record.conversation_id) else record.conversation_id,
                "masked": foreign(record.conversation_id),
                "tool": record.tool,
                "outcome": record.outcome,
                "ms": record.ms,
                "device": (
                    _GATEWAY_WHO if record.provider_client_id == GatewayProvider.id
                    else _who(record.provider_client_id, device)
                ),
                "user": _who(record.user_id, user),
            }
            for record, device, user in rows
        ]


def _deleted(session: Session, condition: Any) -> int:
    result = session.execute(delete(ToolCallRecord).where(condition))
    return cast("CursorResult[Any]", result).rowcount


def prune(now: datetime) -> int:
    """Poda el registro: fuera lo de más de `CALLS_KEEP_DAYS` y, de lo que quede, lo que pase de
    `CALLS_KEEP_ROWS` (los más viejos). Devuelve cuántas filas borró."""
    cutoff = _aware(now).astimezone(UTC) - timedelta(days=CALLS_KEEP_DAYS)
    with Session(get_engine()) as session:
        removed = _deleted(session, col(ToolCallRecord.at) < cutoff)
        overflow = session.execute(
            select(col(ToolCallRecord.id))
            .order_by(col(ToolCallRecord.id).desc())
            .offset(CALLS_KEEP_ROWS)
            .limit(1)
        ).scalar()
        if overflow is not None:
            removed += _deleted(session, col(ToolCallRecord.id) <= overflow)
        session.commit()
    return removed


# --- lo que decide un admin: herramientas desactivadas y familias del hogar -------------
# `ToolCatalog` lleva el espejo en memoria (`load` al arrancar); quien cambia esto se lo dice.


def load_settings() -> tuple[dict[str, str | None], dict[str, set[str]]]:
    """(familia del hogar → aparato o None si está vacante, aparato → herramientas desactivadas),
    para `ToolCatalog.load`."""
    with Session(get_engine()) as session:
        owners = {r.family: r.client_id for r in session.exec(select(ToolFamilyRecord))}
        disabled: dict[str, set[str]] = {}
        for r in session.exec(select(DisabledToolRecord)):
            disabled.setdefault(r.client_id, set()).add(r.tool)
    return owners, disabled


def set_tool_enabled(session: Session, client_id: str, tool: str, enabled: bool) -> bool:
    """Activa o desactiva la herramienta del aparato en `session` (sin `commit`: la fila de
    auditoría va en la misma transacción). False si ya estaba así."""
    record = session.get(DisabledToolRecord, (client_id, tool))
    if enabled == (record is None):
        return False
    if record is None:
        session.add(DisabledToolRecord(client_id=client_id, tool=tool))
    else:
        session.delete(record)
    return True


def claim_family(home_id: str, family: str, client_id: str) -> tuple[bool, str | None]:
    """El primero que declara una familia del hogar que nunca tuvo dueño se la queda, guardado, y
    solo si sigue activo y sin retirar (en el mismo INSERT: un retiro a la vez no la deja a un
    retirado). Devuelve lo que hay en la BD después: (hay fila, su aparato; None = vacante)."""
    claimable = sa_select(
        literal(home_id), literal(family), literal(client_id), literal(False),
        literal(datetime.now(UTC), ToolFamilyRecord.__table__.c.updated_at.type),  # type: ignore[attr-defined]
    ).where(
        exists().where(
            col(ClientRecord.id) == client_id, col(ClientRecord.home_id) == home_id,
            col(ClientRecord.is_active), col(ClientRecord.retired_at).is_(None),
        )
    )
    columns = ("home_id", "family", "client_id", "assigned", "updated_at")
    with Session(get_engine()) as session:
        if session.get(ToolFamilyRecord, (home_id, family)) is None:
            try:
                session.execute(insert(ToolFamilyRecord).from_select(columns, claimable))
                session.commit()
            except IntegrityError:  # otro hilo la guardó entre medias: manda la suya
                session.rollback()
        record = session.get(ToolFamilyRecord, (home_id, family), populate_existing=True)
        return (False, None) if record is None else (True, record.client_id)


def family_device(session: Session, home_id: str, family: str) -> str | None:
    """El aparato que tiene la familia."""
    record = session.get(ToolFamilyRecord, (home_id, family))
    return record.client_id if record is not None else None


def assign_family(session: Session, home_id: str, family: str, client_id: str | None) -> bool:
    """Un admin da la familia a `client_id` (None = vacante: nadie la toma hasta que un admin la
    asigne) en `session`, sin `commit`. False si ya estaba así."""
    record = session.get(ToolFamilyRecord, (home_id, family))
    if record is not None and record.client_id == client_id and (record.assigned or client_id is None):
        return False
    record = record or ToolFamilyRecord(home_id=home_id, family=family)
    record.client_id, record.assigned = client_id, client_id is not None
    record.updated_at = datetime.now(UTC)
    session.add(record)
    return True


def list_families(home_id: str) -> list[dict[str, Any]]:
    """Cada familia del hogar con su aparato (`device_id`, null = sin dueño o vacante) y si la
    eligió un admin."""
    with Session(get_engine()) as session:
        rows = {
            r.family: r for r in session.exec(
                select(ToolFamilyRecord).where(ToolFamilyRecord.home_id == home_id)
            )
        }
        return [
            {
                "family": family,
                "device_id": rows[family].client_id if family in rows else None,
                "assigned": family in rows and rows[family].assigned,
            }
            for family in sorted(HOUSEHOLD_FAMILIES)
        ]


def forget_device(session: Session, client_id: str) -> None:
    """Un aparato retirado: sus familias del hogar quedan vacantes (nadie las toma hasta que un
    admin las asigne) y fuera sus herramientas desactivadas (en la transacción de `retire_client`)."""
    session.execute(
        update(ToolFamilyRecord)
        .where(col(ToolFamilyRecord.client_id) == client_id)
        .values(client_id=None, assigned=False, updated_at=datetime.now(UTC))
    )
    session.execute(delete(DisabledToolRecord).where(col(DisabledToolRecord.client_id) == client_id))


# --- perfiles personales ----------------------------------------------------------------


def sync_profiles(client_id: str, profiles: Sequence[DeviceProfile], now: datetime) -> None:
    """Aplica los perfiles que declara el aparato: añade los nuevos sin enlazar, actualiza
    `label` y `seen_at` de los que siguen y nunca borra (los que faltan pueden volver)."""
    seen = _aware(now)
    with Session(get_engine()) as session:
        for profile in profiles:
            record = session.get(DeviceProfileRecord, (client_id, profile.id))
            if record is None:
                record = DeviceProfileRecord(
                    client_id=client_id, profile_id=profile.id, label=profile.label, seen_at=seen
                )
            record.label = profile.label
            record.seen_at = seen
            session.add(record)
        session.commit()


def list_profiles(client_id: str) -> list[dict[str, Any]]:
    """Los perfiles del aparato con su persona enlazada. `present` = el último sync del aparato
    los incluía (su `seen_at` es el más reciente de ese aparato)."""
    with Session(get_engine()) as session:
        latest = session.exec(
            select(func.max(DeviceProfileRecord.seen_at)).where(
                DeviceProfileRecord.client_id == client_id
            )
        ).one()
        rows = session.exec(
            select(DeviceProfileRecord, UserRecord.display_name)
            .join(UserRecord, col(UserRecord.id) == col(DeviceProfileRecord.user_id), isouter=True)
            .where(DeviceProfileRecord.client_id == client_id)
            .order_by(col(DeviceProfileRecord.profile_id))
        ).all()
        return [
            {
                "id": record.profile_id,
                "label": record.label,
                "seen_at": _aware(record.seen_at),
                "present": latest is not None and record.seen_at == latest,
                "user": _who(record.user_id, name),
            }
            for record, name in rows
        ]


def link_profile(
    client_id: str, profile_id: str, user_id: str | None,
    on_change: Callable[[Session], None] | None = None, lock: Callable[[Session], None] | None = None,
) -> None:
    """Enlaza el perfil con una persona (`None` = lo deja sin enlazar). `ProfileNotFound` si el
    aparato no lo tiene; `InvalidUser` si la persona no es del hogar del aparato o está de baja;
    `ProfileConflict` si ya tiene otro perfil de la misma familia en ese aparato. `on_change` escribe
    la fila de auditoría en la transacción del cambio, solo si hay cambio; `lock` toma la escritura antes
    de leer nada y lanza si ya no vale lo decidido."""
    with Session(get_engine()) as session:
        if lock is not None:
            lock(session)
        record = session.get(DeviceProfileRecord, (client_id, profile_id))
        if record is None:
            raise ProfileNotFound(profile_id)
        if user_id is not None:
            client = session.get(ClientRecord, client_id)
            home_id = client.home_id if client is not None else DEFAULT_HOME_ID
            user = session.get(UserRecord, user_id)
            if (
                user is None
                or not user.is_active
                or session.get(MembershipRecord, (user_id, home_id)) is None
            ):
                raise InvalidUser(user_id)
            others = session.exec(
                select(DeviceProfileRecord.profile_id).where(
                    DeviceProfileRecord.client_id == client_id,
                    DeviceProfileRecord.user_id == user_id,
                    DeviceProfileRecord.profile_id != profile_id,
                )
            ).all()
            if any(_family(other) == _family(profile_id) for other in others):
                raise ProfileConflict(profile_id)
        record.user_id = user_id
        session.add(record)
        if on_change is not None:
            on_change(session)
        session.commit()


def delete_profile(
    client_id: str, profile_id: str, on_change: Callable[[Session], None] | None = None,
    lock: Callable[[Session], None] | None = None,
) -> bool:
    """Borra el perfil. False si no estaba (y `on_change`, la fila de auditoría, no se llama). `lock`,
    como en `link_profile`."""
    with Session(get_engine()) as session:
        if lock is not None:
            lock(session)
        record = session.get(DeviceProfileRecord, (client_id, profile_id))
        if record is None:
            return False
        session.delete(record)
        if on_change is not None:
            on_change(session)
        session.commit()
        return True


def profile_for(client_id: str, user_id: str) -> str | None:
    """El primer perfil de ese aparato enlazado a esa persona, o None."""
    with Session(get_engine()) as session:
        return session.exec(
            select(DeviceProfileRecord.profile_id)
            .where(
                DeviceProfileRecord.client_id == client_id,
                DeviceProfileRecord.user_id == user_id,
            )
            .order_by(col(DeviceProfileRecord.profile_id))
        ).first()


def agent_may_use(agent: str, tool: str) -> bool:
    """`personal_agents.may_use_tool` con su propia sesión."""
    with Session(get_engine()) as session:
        return personal_agents.may_use_tool(session, agent, tool)
