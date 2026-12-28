"""Política de control de Home Assistant (#464, I3): una vista sobre `services/authz.authorize`.

`decide` contesta si quien llama puede hacer una acción sobre una entidad: `allow`, `confirm`
(hace falta `confirm: true`) o `deny` con su `reason` estable. La decisión es de `authorize`
(`everyday` = `operate`, `delicate` = `sensitive`, la exposición a Assist y el ajuste de la
entidad son reglas de recurso); aquí solo se traduce a los motivos que ve el
cliente (`delicate_requires_admin` sigue siendo el de hoy). Es pura: sin E/S y sin `await`.

Falla cerrado: sin exposición confirmada (`False` o `None`, que es «HA no dio la lista»)
quien no es admin no actúa, y cualquier excepción aquí dentro es deny `policy_error`
(`safe_decide`; las rutas llaman a `decide_entity`).
"""

import logging
from dataclasses import dataclass, field, replace
from typing import Final, Literal

from fogar_gateway.services.authz import (
    Action,
    Actor,
    Override,
    Principal,
    Resource,
    actor_from_principal,
    authorize,
)
from fogar_gateway.services.authz import Decision as AuthzDecision
from fogar_gateway.services.authz.registry import HA_ENTITY_ACT, HA_ENTITY_ACT_DELICATE
from fogar_gateway.services.ha import actions as catalog
from fogar_gateway.services.ha.actions import ActionSpec, Level
from fogar_gateway.services.ha.rules import forbidden
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.stats import gateway_stats

logger = logging.getLogger(__name__)

ActorKind = Literal["machine", "admin", "limited"]
__all__ = [
    "ActorKind", "Decision", "DenyReason", "Everyday", "Mode", "Setting", "action_of", "actor_kind",
    "can_be_everyday", "decide", "decide_entity", "in_force", "kind_of", "safe_decide",
    "security_floor",
]
# Lo que se guarda como ajuste de una entidad. `everyday` («Cotidiana») no llega a `authorize`: aquí
# se decide si rebaja la acción, y solo a lo desconocido (`actions.classifiable`).
Mode = Literal["all_delicate", "blocked", "everyday"]


@dataclass(frozen=True)
class Everyday:
    """El ajuste «Cotidiana» y la entidad a la que se le dio: el id interno del registro de HA, que no
    cambia al renombrarla y es otro si otro aparato acaba con el mismo `entity_id`."""

    registry_id: str | None


Setting = Override | Everyday


# Los motivos de un `deny` (los ve el cliente en `reason`). `missing_scope` no sale de `decide`: lo
# pone `/controls` cuando quien llama no tiene `home:control`.
DenyReason = Literal[
    "entity_blocked", "not_exposed", "delicate_requires_admin", "policy_error", "missing_scope", "house_rule"
]


@dataclass(frozen=True)
class Decision:
    kind: Literal["allow", "confirm", "deny"]
    reason: DenyReason | None = None  # solo en deny
    # La decisión de `authorize` de la que sale (con el motivo fino, que va a la auditoría); None si
    # la política falló. No cuenta para la igualdad: el cable es `kind` y `reason`.
    fine: AuthzDecision | None = field(default=None, compare=False, repr=False)


# Lo que ve el cliente de cada motivo de `authorize`; solo un acto delicado de quien no es admin
# da `insufficient_role` o `missing_scope`, y lo que no esté aquí es `policy_error`.
_WIRE: Final[dict[str, DenyReason]] = {
    "entity_blocked": "entity_blocked",
    "house_rule": "house_rule",
    "not_exposed": "not_exposed",
    "insufficient_role": "delicate_requires_admin",
    "missing_scope": "delicate_requires_admin",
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
    """`kind_of` de quien llama por HTTP."""
    return kind_of(actor_from_principal(principal, ""))


def kind_of(who: Actor) -> ActorKind:
    """The policy's view of an `Actor` (the same one the audit records): `system` is the machine;
    anyone else is `admin` only if `authorize` would let them do a sensitive act over HTTP (the
    permission and `home:admin` on the device: the phone of an owner that only asked for
    `home:control` is `limited`). The channel is ignored on purpose: the agent ceiling is the
    tools' business, this only says who the person is."""
    if who.kind == "system":
        return "machine"
    return "limited" if authorize(_plain(who), HA_ENTITY_ACT_DELICATE).effect == "deny" else "admin"


def _plain(who: Actor) -> Actor:
    return replace(who, channel="http")


def decide(
    who: Actor, level: Level, exposed: bool | None, override: Override | None,
    *, security: bool = False, ruled_out: bool = False,
) -> Decision:
    """`who` por HTTP, venga por donde venga: el techo del agente lo aplican sus herramientas."""
    if override not in (None, "all_delicate", "blocked"):
        raise ValueError("override")
    # Lo que no es `everyday` a secas es delicado: un nivel desconocido nunca es allow.
    resource = Resource("ha_entity", None, exposed, override, ruled_out=ruled_out, security_floor=security)
    d = authorize(_plain(who), action_of(level), resource)
    if d.effect != "deny":
        return Decision(d.effect, fine=d)
    return Decision("deny", _WIRE.get(d.reason or "", "policy_error"), fine=d)


def action_of(level: Level) -> Action:
    """La acción de `authorize` de un nivel del catálogo (lo que no es `everyday` es delicado)."""
    return HA_ENTITY_ACT if level == "everyday" else HA_ENTITY_ACT_DELICATE


def _is_own_switch(entity: dict) -> bool:
    """El interruptor de la integración de Fogar: corta el acceso de Fogar a la casa, así que desde
    Fogar no se toca. Se reconoce por su integración, no por su `entity_id`, que se puede cambiar."""
    return entity.get("domain") == "switch" and entity.get("platform") == "fogar"


def in_force(entity: dict, setting: Setting | None) -> Setting | None:
    """El ajuste que vale hoy para esta entidad: el interruptor propio está siempre bloqueado y una
    «Cotidiana» que se dio a otra entidad del registro no vale."""
    if _is_own_switch(entity):
        return "blocked"
    if isinstance(setting, Everyday):
        registry_id = entity.get("registry_id")
        if not isinstance(registry_id, str) or registry_id != setting.registry_id:
            return None
    return setting


def can_be_everyday(entity: dict) -> bool:
    """Si alguna acción de la entidad pide permiso solo por no saberse qué hace."""
    return not _is_own_switch(entity) and any(
        catalog.classifiable(spec, entity) for spec in catalog.available(entity)
    )


def _failed(e: Exception) -> Decision:
    gateway_stats.ha_policy_error()
    logger.error("ha: la política falló (%s): se deniega", describe_error(e))
    return Decision("deny", "policy_error")


def decide_entity(
    who: Actor, spec: ActionSpec, entity: dict, exposed: bool | None, setting: Setting | None
) -> Decision:
    """La decisión de una acción sobre una entidad de la copia, con su ajuste guardado. Es la única
    que llaman la orden, los controles del panel y las herramientas del agente. Falla cerrado."""
    try:
        level = catalog.level_of(spec, entity)
        override = in_force(entity, setting)
        if isinstance(override, Everyday):
            if catalog.classifiable(spec, entity):
                level = "everyday"
            override = None
        security = security_floor(spec.domain, spec.action, entity.get("device_class"))
        ruled_out = forbidden(who.rules, spec, entity)
    except Exception as e:  # noqa: BLE001 — frontera: la política falla cerrado
        return _failed(e)
    return safe_decide(who, level, exposed, override, security=security, ruled_out=ruled_out)


def safe_decide(
    who: Actor, level: Level, exposed: bool | None, override: Override | None,
    *, security: bool = False, ruled_out: bool = False,
) -> Decision:
    """`decide` sin que nada salga de aquí: un fallo de la política nunca abre la puerta."""
    try:
        return decide(who, level, exposed, override, security=security, ruled_out=ruled_out)
    except Exception as e:  # noqa: BLE001 — frontera: la política falla cerrado
        return _failed(e)
