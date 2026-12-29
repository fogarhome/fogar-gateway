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

La matriz es la de los tres roles de serie. Quien trae su lista de acciones (`Actor.actions`, un rol
propio) puede esas y ninguna más; todo lo demás (scope, techo, dueño, recurso) le vale igual.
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
from fogar_gateway.services.authz.registry import ACTIONS, CREDENTIAL, HA_ENTITY_ACT_DELICATE, NEVER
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
# Hablar por el agente de una conversación del hogar; decidir lo que pide también lo es.
_SPEAKS: Final = frozenset({
    "conversations.write", "conversations.stream", "openai.chat.write",
    "approvals.resolve", "approvals.resolve.sensitive",
})
_CHANNELS: Final = frozenset(get_args(Channel))
# Excepciones de la política por tipo (lo único que se cuenta y se loguea, nunca su texto).
policy_errors: Counter[str] = Counter()


def _rank(level: str) -> int:
    return LEVELS.index(level)


def _granted(actor: Actor, role: Role, action: Action, level: Level) -> bool:
    """¿Su rol le permite `action`, que con este recurso vale `level`?"""
    if actor.kind == "system":
        return True
    if actor.actions is None:  # un rol de serie: por nivel
        return _rank(level) <= _rank("operate") or role in ADMIN_ROLES
    # Una entidad que sube a delicada (`all_delicate`, seguridad física) pide además ese permiso.
    return action.id in actor.actions and (
        level == action.level or HA_ENTITY_ACT_DELICATE.id in actor.actions
    )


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
            if (
                not system and action.id in _SPEAKS and resource.owner_user_id is None
                and not speaks_for_home(actor, action.id)
            ):
                return decision("deny", "insufficient_role")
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
    admin_scope = system or HOME_ADMIN in actor.scopes
    if ha and resource is not None and resource.exposed is not True and not (
        # Quien puede lo delicado ve la casa entera, expuesta a Assist o no.
        admin_scope and _granted(actor, role, HA_ENTITY_ACT_DELICATE, HA_ENTITY_ACT_DELICATE.level)
    ):
        return decision("deny", "not_exposed")
    # Antes que el rol: lo prohibido no se arregla pidiendo permiso ni confirmando.
    if resource is not None and resource.ruled_out and not system:
        return decision("deny", "house_rule")
    if not _granted(actor, role, action, level):
        return decision("deny", "insufficient_role")
    if _rank(level) <= _rank("operate"):
        return decision("allow")
    if not admin_scope:
        return decision("deny", "missing_scope")
    # Tocar a un dueño o su aparato (o dar ese rol): solo un dueño o la máquina.
    if resource is not None and resource.owner and not (system or role == OWNER):
        return decision("deny", "owner_required")
    # Tocar a quien puede más (su contraseña, su clave) es ponerse en su lugar.
    if resource is not None and resource.beyond and not (system or action.read_only):
        return decision("deny", "beyond_you")
    # Con la contraseña o la llave de otra persona se entra como ella: nadie más que la máquina (que ya
    # salió arriba) la fija ni la recibe, tampoco un dueño ni un rol propio. Una contraseña, ni la propia:
    # esa se cambia con la actual (`self.password.set`), no con un token que alguien pudo robar. Sin
    # recurso (la puerta de la ruta, `/auth/me`) no hay de quién: lo decide la ruta, que siempre lo pasa.
    if action.id in CREDENTIAL and resource is not None and (
        resource.type == "person"
        or (resource.type == "device" and resource.person not in (None, actor.user_id))
    ):
        return decision("deny", "others_credential")
    if level == "manage" or action.read_only:
        return decision("allow")
    return decision("confirm")  # un acto sensible: el mismo llamante repite con `confirm: true`


def speaks_for_home(actor: Actor, action_id: str = "conversations.write") -> bool:
    """¿Puede hablar en una conversación del hogar? Allí el agente actúa como un miembro, también
    cuando ya no se sabe quién lo pidió (una tarea programada) o cuando el mensaje se suma al turno de
    otro: quien no puede tocar la casa, o tiene en ella más prohibiciones que un miembro, la lee pero no
    escribe. Un aparato del hogar (sin persona) sí escribe aunque el hogar no deje a un miembro tocar la
    casa: es el rol Miembro mismo, y lo que pide el agente en un turno con su mensaje vale lo de todos los
    que hablan en él (`store.speaker_actions`). Decidir lo que pide el agente (`approvals.*`), no."""
    if actor.rules is not None and not actor.rules.speaks:
        return False
    if actor.actions is None or {"ha.home.read", "ha.entity.act"} <= actor.actions:
        return True
    return actor.kind == "unknown" and actor.user_id is None and not action_id.startswith("approvals.")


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
    Uno está si no se deniega ninguna de sus acciones (un acto sensible pide confirmar, pero se puede
    hacer): `manage` es «es administrador» para el panel y las apps, y con una acción suelta no lo es.
    Hablar por los altavoces no cuenta: sin ese permiso se sigue siendo `operate`."""
    denied = {
        a.level for a in ACTIONS.values()
        if a.id not in NEVER | {"announce.say"} and safe_authorize(actor, a).effect == "deny"
    }
    return [level for level in LEVELS if level not in denied]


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
    necesita en `read`/`operate`. Con él, `sensitive` y `manage` se deniegan (salvo a un rol propio que los liste).
    La auditoría de un corte lo anota como `member`."""
    kind: ActorKind = "person" if device.user_id is not None else "unknown"
    return Actor(
        kind, MEMBER, device.home_id, device.user_id, device.id, device.scopes, channel, trace_id,
        agents=device.agents, actions=device.actions, rules=device.rules,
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
            agents=device.agents, actions=device.actions, rules=device.rules,
        )
    return Actor(
        "unknown", MEMBER, device.home_id, None, device.id, device.scopes, channel, trace_id,
        agents=device.agents, actions=device.actions, rules=device.rules,
    )
