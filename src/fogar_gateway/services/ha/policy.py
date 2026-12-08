"""Política de control de Home Assistant (#464, I3): una vista sobre `services/authz.authorize`.

`decide` contesta si quien llama puede hacer una acción sobre una entidad: `allow`, `confirm`
(hace falta `confirm: true`) o `deny` con su `reason` estable. La decisión es de `authorize`
(`everyday` = `operate`, `delicate` = `sensitive`, la exposición a Assist y el ajuste de la
entidad son reglas de recurso); aquí solo se traduce a los tres actores y a los motivos que ve el
cliente (`delicate_requires_admin` sigue siendo el de hoy). Es pura: sin E/S y sin `await`.

Falla cerrado: sin exposición confirmada (`False` o `None`, que es «HA no dio la lista»)
quien no es admin no actúa, y cualquier excepción aquí dentro es deny `policy_error`
(`safe_decide`, que es lo que llaman las rutas).
"""

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final, Literal, get_args

from fogar_gateway.services.authz import (
    Action,
    Actor,
    Machine,
    Override,
    Principal,
    Resource,
    authorize,
)
from fogar_gateway.services.authz import ActorKind as AuthzActorKind
from fogar_gateway.services.authz import Decision as AuthzDecision
from fogar_gateway.services.authz.registry import HA_ENTITY_ACT, HA_ENTITY_ACT_DELICATE
from fogar_gateway.services.ha.actions import Level
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import ALL_SCOPES, HOME_ADMIN, MEMBER, Role
from fogar_gateway.services.stats import gateway_stats

logger = logging.getLogger(__name__)

ActorKind = Literal["machine", "admin", "limited"]
__all__ = [
    "ActorKind", "Decision", "DenyReason", "Override", "action_of", "actor_kind", "decide",
    "kind_of", "safe_decide", "security_floor",
]
# Los motivos de un `deny` (los ve el cliente en `reason`). `missing_scope` no sale de `decide`: lo
# pone `/controls` cuando quien llama no tiene `home:control`.
DenyReason = Literal[
    "entity_blocked", "not_exposed", "delicate_requires_admin", "policy_error", "missing_scope"
]


@dataclass(frozen=True)
class Decision:
    kind: Literal["allow", "confirm", "deny"]
    reason: DenyReason | None = None  # solo en deny
    # La decisión de `authorize` de la que sale (con el motivo fino, que va a la auditoría); None si
    # la política falló. No cuenta para la igualdad: el cable es `kind` y `reason`.
    fine: AuthzDecision | None = field(default=None, compare=False, repr=False)


def _who(kind: AuthzActorKind, role: Role, scopes: Iterable[str]) -> Actor:
    return Actor(kind, role, None, None, None, frozenset(scopes), "http", "")


# Lo que ve el cliente de cada motivo de `authorize`; solo un acto delicado de quien no es admin
# da `insufficient_role` o `missing_scope`, y lo que no esté aquí es `policy_error`.
_WIRE: Final[dict[str, DenyReason]] = {
    "entity_blocked": "entity_blocked",
    "not_exposed": "not_exposed",
    "insufficient_role": "delicate_requires_admin",
    "missing_scope": "delicate_requires_admin",
}
# Los tres actores de HA como `Actor`: la máquina, un admin (rol admin y `home:admin` en el aparato)
# y el resto (un aparato del hogar o una persona sin `home:admin`: member).
_ACTORS: Final = {
    "machine": _who("system", "owner", ALL_SCOPES),
    "admin": _who("person", "admin", {HOME_ADMIN}),
    "limited": _who("unknown", "member", ()),
}


# El suelo `sensitive` de la seguridad física (ADR §2.4): abrir una cerradura, desarmar la alarma y
# abrir un garaje, una cancela o una puerta. Es una tabla propia, no el nivel del catálogo: si el
# catálogo se equivoca (o alguien baja ahí un nivel), `authorize` sigue sin dejarlo por debajo.
_SECURITY_ACTIONS: Final = frozenset({
    ("lock", "unlock"), ("lock", "open"), ("alarm_control_panel", "alarm_disarm"),
})
_SECURITY_COVERS: Final = frozenset({"garage", "gate", "door"})
_SECURITY_COVER_ACTIONS: Final = frozenset({"open_cover", "set_cover_position"})


def security_floor(domain: str, action: str, device_class: object) -> bool:
    """True si la acción es de seguridad física: nunca por debajo de `sensitive`."""
    if domain == "cover":
        return action in _SECURITY_COVER_ACTIONS and device_class in _SECURITY_COVERS
    return (domain, action) in _SECURITY_ACTIONS


def actor_kind(principal: Principal) -> ActorKind:
    """Admin = lo que `authorize` deja hacer un acto sensible: rol admin/owner y `home:admin` en
    los scopes efectivos del aparato (el móvil de una dueña que solo pidió `home:control` es
    `limited`, como un miembro o un aparato del hogar)."""
    if isinstance(principal, Machine):
        return "machine"
    # Solo importan la membresía (el rol de esta petición) y los scopes del aparato.
    m = principal.membership
    return kind_of(
        _who("person" if m else "unknown", m.role if m else MEMBER, principal.device.scopes)
    )


def kind_of(who: Actor) -> ActorKind:
    """The policy's view of an `Actor` (the same one the audit records): `system` is the machine;
    anyone else is `admin` only if `authorize` would let them do a sensitive act over HTTP (role
    admin/owner and `home:admin`). The channel is ignored on purpose: the agent ceiling is the
    tools' business, this only says who the person is."""
    if who.kind == "system":
        return "machine"
    plain = _who(who.kind, who.role, who.scopes)
    return "limited" if authorize(plain, HA_ENTITY_ACT_DELICATE).effect == "deny" else "admin"


def decide(
    actor: ActorKind, level: Level, exposed: bool | None, override: Override | None,
    *, security: bool = False,
) -> Decision:
    if override not in (None, "all_delicate", "blocked"):
        raise ValueError("override")
    if actor not in get_args(ActorKind):
        raise ValueError("actor")
    # Lo que no es `everyday` a secas es delicado: un nivel desconocido nunca es allow.
    resource = Resource("ha_entity", None, exposed, override, security_floor=security)
    d = authorize(_ACTORS[actor], action_of(level), resource)
    if d.effect != "deny":
        return Decision(d.effect, fine=d)
    return Decision("deny", _WIRE.get(d.reason or "", "policy_error"), fine=d)


def action_of(level: Level) -> Action:
    """La acción de `authorize` de un nivel del catálogo (lo que no es `everyday` es delicado)."""
    return HA_ENTITY_ACT if level == "everyday" else HA_ENTITY_ACT_DELICATE


def safe_decide(
    actor: ActorKind, level: Level, exposed: bool | None, override: Override | None,
    *, security: bool = False,
) -> Decision:
    """`decide` sin que nada salga de aquí: un fallo de la política nunca abre la puerta."""
    try:
        return decide(actor, level, exposed, override, security=security)
    except Exception as e:  # noqa: BLE001 — frontera: la política falla cerrado
        gateway_stats.ha_policy_error()
        logger.error("ha: la política falló (%s): se deniega", describe_error(e))
        return Decision("deny", "policy_error")
