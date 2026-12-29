"""Los roles guardados (`roles`): los propios y los de serie que alguien ajustó. Aquí se lee qué permite
el rol de una persona; lo usan la búsqueda del aparato, el inicio de sesión, el turno del agente y las
rutas."""

import json
import logging

from sqlmodel import Session, select

from fogar_gateway.db.models import HaRuleRecord, MembershipRecord, RoleRecord
from fogar_gateway.services.authz.permissions import ALL, BY_ID, MEMBER_DEFAULT, actions_of
from fogar_gateway.services.authz.registry import ACTIONS, HA_ENTITY_ACT, HA_HOME_READ
from fogar_gateway.services.ha.rules import HouseRules, Rule, house_rules
from fogar_gateway.services.scopes import ADMIN, ADMIN_ROLES, MEMBER, OWNER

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


# Lo que un rol de serie sin ajustar puede, por nivel (`authorize`), como lista de acciones.
_BY_LEVEL = frozenset(a.id for a in ACTIONS.values() if a.level in ("read", "operate"))
_HOUSE = frozenset({HA_HOME_READ.id, HA_ENTITY_ACT.id})


def household_actions(session: Session, home_id: str) -> frozenset[str] | None:
    """`Actor.actions` de un aparato del hogar (sin persona: la tele, Home Assistant) y del agente en la
    conversación del hogar cuando no hay una persona detrás: en la casa, lo que el hogar dejó al rol
    Miembro; lo demás, lo de siempre (sus canales y sus herramientas los abren sus scopes). None = el
    rol Miembro deja ver y controlar la casa (sin ajustar, o ajustado sin tocar eso): como siempre."""
    role = adjusted(session, home_id, MEMBER)
    if role is None:
        return None
    missing = _HOUSE - actions_of(stored_permissions(role))
    return _BY_LEVEL - missing if missing else None


def custom_actions(session: Session, m: MembershipRecord | None) -> frozenset[str] | None:
    """`Actor.actions` de esa persona."""
    permissions = custom_permissions(session, m)
    return None if permissions is None else actions_of(permissions)


def house_rules_of(session: Session, home_id: str, m: MembershipRecord | None) -> HouseRules | None:
    """Las reglas de la casa de esa persona: las suyas y las de su rol. Sin persona (un aparato del hogar,
    una conversación del hogar), las del rol Miembro. Un dueño no tiene."""
    if m is not None and m.role == OWNER:
        return None
    rows = session.exec(select(HaRuleRecord).where(HaRuleRecord.home_id == home_id)).all()
    if not rows:
        return None
    builtin = ADMIN if m is not None and m.role == ADMIN else MEMBER
    member = [_rule(r) for r in rows if r.builtin == MEMBER]
    if m is not None and m.role_id is not None:
        role = [_rule(r) for r in rows if r.role_id == m.role_id]
    else:
        role = [_rule(r) for r in rows if r.builtin == builtin]
    own = [_rule(r) for r in rows if m is not None and r.user_id == m.user_id]
    return house_rules(own, role, member)


def _rule(r: HaRuleRecord) -> Rule:
    if r.effect not in ("allow", "deny"):
        return Rule("?")  # ilegible: prohíbe todo
    return Rule(r.target, r.effect == "allow", r.entity_id, r.registry_id, r.device_id, r.area_id, r.domain)


def permissions_of(session: Session, m: MembershipRecord) -> frozenset[str]:
    """Los de cualquiera, también los de serie: para comparar quién puede más."""
    custom = custom_permissions(session, m)
    return default_permissions(m.role) if custom is None else custom


def default_permissions(role: str) -> frozenset[str]:
    """Los de un rol de serie como viene; uno desconocido, ninguno."""
    return ALL if role in ADMIN_ROLES else MEMBER_DEFAULT if role == MEMBER else frozenset()
