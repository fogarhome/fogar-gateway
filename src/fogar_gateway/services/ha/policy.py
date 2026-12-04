"""Política de control de Home Assistant (#464, I3): el único sitio donde se decide.

`decide` contesta si quien llama puede hacer una acción sobre una entidad: `allow`,
`confirm` (hace falta `confirm: true`) o `deny` con su `reason` estable. Es pura: sin E/S
y sin `await`; todo lo que necesita se lo dan ya leído (quién llama, el nivel de la acción
en el catálogo, si la entidad está expuesta a Assist y el ajuste de la entidad).

Falla cerrado: sin exposición confirmada (`False` o `None`, que es «HA no dio la lista»)
quien no es admin no actúa, y cualquier excepción aquí dentro es deny `policy_error`
(`safe_decide`, que es lo que llaman las rutas).
"""

import logging
from dataclasses import dataclass
from typing import Literal, get_args

from fogar_gateway.api.deps import Machine, Principal
from fogar_gateway.services.ha.actions import Level
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import HOME_ADMIN
from fogar_gateway.services.stats import gateway_stats

logger = logging.getLogger(__name__)

ActorKind = Literal["machine", "admin", "limited"]
Override = Literal["all_delicate", "blocked"]
# Los motivos de un `deny` (los ve el cliente en `reason`). `missing_scope` no sale de `decide`: lo
# pone `/controls` cuando quien llama no tiene `home:control`.
DenyReason = Literal[
    "entity_blocked", "not_exposed", "delicate_requires_admin", "policy_error", "missing_scope"
]


@dataclass(frozen=True)
class Decision:
    kind: Literal["allow", "confirm", "deny"]
    reason: DenyReason | None = None  # solo en deny


def actor_kind(principal: Principal) -> ActorKind:
    """Admin lo decide el aparato, no la persona: cuenta quien llama con `home:admin` entre
    los scopes efectivos de ese aparato. El móvil de una dueña que solo pidió `home:control`
    es `limited`, como un miembro o un aparato del hogar."""
    if isinstance(principal, Machine):
        return "machine"
    return "admin" if HOME_ADMIN in principal.device.scopes else "limited"


def decide(
    actor: ActorKind, level: Level, exposed: bool | None, override: Override | None
) -> Decision:
    """El orden importa: el bloqueo, el ajuste que lo vuelve todo delicado, y la tabla."""
    if override == "blocked":
        return Decision("deny", "entity_blocked")
    if override not in (None, "all_delicate"):
        raise ValueError("override")
    if actor not in get_args(ActorKind):
        raise ValueError("actor")
    # Lo que no es `everyday` a secas es delicado: un nivel desconocido nunca es allow.
    delicate = override == "all_delicate" or level != "everyday"
    if actor in ("machine", "admin"):
        return Decision("confirm") if delicate else Decision("allow")
    if exposed is not True:
        return Decision("deny", "not_exposed")
    if delicate:
        return Decision("deny", "delicate_requires_admin")
    return Decision("allow")


def safe_decide(
    actor: ActorKind, level: Level, exposed: bool | None, override: Override | None
) -> Decision:
    """`decide` sin que nada salga de aquí: un fallo de la política nunca abre la puerta."""
    try:
        return decide(actor, level, exposed, override)
    except Exception as e:  # noqa: BLE001 — frontera: la política falla cerrado
        gateway_stats.ha_policy_error()
        logger.error("ha: la política falló (%s): se deniega", describe_error(e))
        return Decision("deny", "policy_error")
