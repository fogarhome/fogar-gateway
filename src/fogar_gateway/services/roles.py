"""Los roles guardados (`roles`): los propios y los de serie que alguien ajustó. Aquí se lee qué permite
el rol de una persona; lo usan la búsqueda del aparato, el inicio de sesión, el turno del agente y las
rutas."""

import json
import logging

from sqlmodel import Session, select

from fogar_gateway.db.models import MembershipRecord, RoleRecord
from fogar_gateway.services.authz.permissions import ALL, BY_ID, MEMBER_DEFAULT, actions_of
from fogar_gateway.services.scopes import ADMIN_ROLES, MEMBER, OWNER

logger = logging.getLogger(__name__)


def stored_permissions(role: RoleRecord) -> frozenset[str]:
    """Los de la fila; ilegible = ninguno. Uno que ya no existe no cuenta."""
    try:
        raw = json.loads(role.permissions)
    except ValueError:
        raw = None
    if not isinstance(raw, list):
        logger.error("Rol %s: permisos ilegibles; ninguno.", role.id)
        return frozenset()
    return frozenset(p for p in raw if isinstance(p, str) and p in BY_ID)


def adjusted(session: Session, home_id: str, builtin: str) -> RoleRecord | None:
    """La fila de un rol de serie que alguien ajustó; None = como venía."""
    return session.exec(
        select(RoleRecord).where(RoleRecord.home_id == home_id, RoleRecord.builtin == builtin)
    ).first()


def custom_permissions(session: Session, m: MembershipRecord | None) -> frozenset[str] | None:
    """Los permisos de quien tiene un rol propio o uno de serie ajustado. None = de serie, tal cual (lo
    decide el nivel) o un dueño, que no se ajusta. Un rol que ya no está no da nada."""
    if m is None or m.role == OWNER:
        return None
    if m.role_id is not None:
        role = session.get(RoleRecord, m.role_id)
        return stored_permissions(role) if role is not None and role.home_id == m.home_id else frozenset()
    role = adjusted(session, m.home_id, m.role)
    return None if role is None else stored_permissions(role)


def custom_actions(session: Session, m: MembershipRecord | None) -> frozenset[str] | None:
    """`Actor.actions` de esa persona."""
    permissions = custom_permissions(session, m)
    return None if permissions is None else actions_of(permissions)


def permissions_of(session: Session, m: MembershipRecord) -> frozenset[str]:
    """Los de cualquiera, también los de serie: para comparar quién puede más."""
    custom = custom_permissions(session, m)
    return default_permissions(m.role) if custom is None else custom


def default_permissions(role: str) -> frozenset[str]:
    """Los de un rol de serie como viene; uno desconocido, ninguno."""
    return ALL if role in ADMIN_ROLES else MEMBER_DEFAULT if role == MEMBER else frozenset()
