"""`authorize`: la única función que decide qué puede hacer quien actúa (ADR 2026-12-04).

Pura: sin E/S ni `await`; lo que necesita (rol, exposición, ajuste) llega ya leído. Falla
cerrado: un nivel, un tipo de actor o un canal desconocidos son deny `policy_error`, y
`safe_authorize` convierte cualquier excepción en lo mismo.

Matriz (el scope abre el canal; esto decide el privilegio):

| nivel     | unknown = member | member | admin / owner      | system             |
|-----------|------------------|--------|--------------------|--------------------|
| read      | allow            | allow  | allow              | allow              |
| operate   | allow            | allow  | allow              | allow              |
| sensitive | deny             | deny   | confirm (acto)/allow (lectura) | idem   |
| manage    | deny             | deny   | allow              | allow              |

`sensitive` y `manage` exigen además `home:admin` entre los scopes del aparato (si no, deny
`missing_scope`). El canal `agent` tiene techo `operate`.
"""

import logging
from collections import Counter
from typing import Final, get_args

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.authz.model import (
    LEVELS,
    Action,
    Actor,
    ActorKind,
    Channel,
    Decision,
    DenyReason,
    Effect,
    Level,
    Resource,
)
from fogar_gateway.services.authz.principal import Machine, Principal
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import (
    ADMIN_ROLES,
    ALL_SCOPES,
    HOME_ADMIN,
    MEMBER,
    OWNER,
    Role,
)

logger = logging.getLogger(__name__)

_ROLES: Final = frozenset(get_args(Role))
_KINDS: Final = frozenset(get_args(ActorKind))
_CHANNELS: Final = frozenset(get_args(Channel))
# Excepciones de la política por tipo (lo único que se cuenta y se loguea, nunca su texto).
policy_errors: Counter[str] = Counter()


def _rank(level: str) -> int:
    return LEVELS.index(level)


def authorize(actor: Actor, action: Action, resource: Resource | None = None) -> Decision:
    level: Level = action.level

    def decision(effect: Effect, reason: DenyReason | None = None) -> Decision:
        return Decision(effect, reason, level, action.id)

    if level not in LEVELS or actor.kind not in _KINDS or actor.channel not in _CHANNELS:
        return decision("deny", "policy_error")
    if actor.channel == "agent" and _rank(level) > _rank("operate"):
        return decision("deny", "agent_ceiling")
    system = actor.kind == "system"
    # La recuperación no depende del registro ni del recurso.
    if system and level == "manage":
        return decision("allow")

    ha = resource is not None and resource.type == "ha_entity"
    if resource is not None:
        # Cada tipo de recurso trae sus reglas; uno sin regla propia no hereda las de otro.
        if resource.type in ("person", "device"):
            if resource.owner is None:  # sin saber si es de un dueño, no se decide
                return decision("deny", "policy_error")
        elif resource.type == "conversation":
            if not system and not _sees_conversation(actor, resource):
                return decision("deny", "not_visible")
        elif resource.type != "ha_entity":
            return decision("deny", "policy_error")
        elif resource.override == "blocked":
            return decision("deny", "entity_blocked")
        elif resource.override not in (None, "all_delicate"):
            return decision("deny", "policy_error")
        elif (
            resource.override == "all_delicate" or resource.security_floor
        ) and _rank(level) < _rank("sensitive"):
            level = "sensitive"
            if actor.channel == "agent":
                return decision("deny", "agent_ceiling")

    # Desconocido = member; un rol que no es uno de los tres también.
    role: Role = OWNER if system else MEMBER
    if actor.kind == "person" and actor.role in _ROLES:
        role = actor.role
    privileged = system or (role in ADMIN_ROLES and HOME_ADMIN in actor.scopes)
    if ha and resource is not None and not privileged and resource.exposed is not True:
        return decision("deny", "not_exposed")
    if _rank(level) <= _rank("operate"):
        return decision("allow")
    if not privileged:
        return decision("deny", "insufficient_role" if role not in ADMIN_ROLES else "missing_scope")
    # Tocar a un dueño o su aparato (o dar ese rol): solo un dueño o la máquina.
    if resource is not None and resource.owner and not (system or role == OWNER):
        return decision("deny", "owner_required")
    if level == "manage" or action.read_only:
        return decision("allow")
    return decision("confirm")  # un acto sensible: el mismo llamante repite con `confirm: true`


def _sees_conversation(actor: Actor, resource: Resource) -> bool:
    """`visible_to`: las del hogar las ve toda persona o aparato de ese hogar; una privada, solo su
    dueño (ni un admin). Con los agentes limitados, además, la de un agente que no puede usar no
    existe para él, salvo que sea suya (la lee, no la continúa). Sin saber su agente, no se ve."""
    if (
        actor.home_id is None
        or resource.home_id != actor.home_id
        or resource.owner_user_id not in (None, actor.user_id)
    ):
        return False
    # Un aparato del hogar no tiene conversaciones suyas: `None == None` no cuenta.
    own = actor.user_id is not None and resource.owner_user_id == actor.user_id
    return own or actor.agents is None or resource.agent in actor.agents


def usable_levels(actor: Actor) -> list[Level]:
    """Los niveles que `actor` puede usar por HTTP (para `/auth/me`: el panel no calcula «admin»).
    Uno está si no se deniega: un acto sensible pide confirmar, pero se puede hacer."""
    return [
        level for level in LEVELS
        if safe_authorize(actor, Action(f"probe.{level}", level)).effect != "deny"
    ]


def safe_authorize(actor: Actor, action: Action, resource: Resource | None = None) -> Decision:
    """`authorize` sin que nada salga de aquí: un fallo de la política nunca abre la puerta."""
    try:
        return authorize(actor, action, resource)
    except Exception as e:  # noqa: BLE001 — frontera: la política falla cerrado
        name = describe_error(e)
        policy_errors[name] += 1
        logger.error("authz: la política falló (%s): se deniega", name)
        return Decision("deny", "policy_error", getattr(action, "level", "manage"), getattr(action, "id", "?"))


def device_actor(device: Client, channel: Channel, trace_id: str) -> Actor:
    """El `Actor` de un aparato en un WebSocket, sin leer su rol (el handshake y la revalidación
    no lo tienen a mano): una persona o un `unknown` con rol `member`, que es lo que `authorize`
    necesita en `read`/`operate`. Con él, `sensitive` y `manage` se deniegan: es el cierre seguro.
    La auditoría de un corte lo anota como `member`."""
    kind: ActorKind = "person" if device.user_id is not None else "unknown"
    return Actor(
        kind, MEMBER, device.home_id, device.user_id, device.id, device.scopes, channel, trace_id,
        agents=device.agents,
    )


def channel_decision(actor: Actor, action: Action, scope: str) -> Decision:
    """La decisión de un WebSocket (handshake y revalidación): el scope del canal abre la puerta
    (deny `missing_scope`, el 4011 de siempre) y `authorize` decide la acción."""
    if scope not in actor.scopes:
        return Decision("deny", "missing_scope", action.level, action.id)
    return safe_authorize(actor, action)


def actor_from_principal(
    principal: Principal, trace_id: str, channel: Channel = "http"
) -> Actor:
    """El `Actor` de una petición. La máquina es `system`; un aparato personal, su persona con el
    rol de ESTA petición (leído con la membresía); un aparato del hogar —o uno personal sin
    persona activa, que no debería pasar— es `unknown`, rol `member`."""
    if isinstance(principal, Machine):
        return Actor("system", OWNER, None, None, None, ALL_SCOPES, channel, trace_id)
    device = principal.device
    if device.user_id is not None and principal.user is not None and principal.membership is not None:
        role = principal.membership.role
        return Actor(
            "person", role if role in _ROLES else MEMBER,  # type: ignore[arg-type]
            device.home_id, device.user_id, device.id, device.scopes, channel, trace_id,
            agents=device.agents,
        )
    return Actor(
        "unknown", MEMBER, device.home_id, None, device.id, device.scopes, channel, trace_id,
        agents=device.agents,
    )
