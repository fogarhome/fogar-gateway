"""Permisos de las herramientas de los aparatos (#480): puro, sin red ni base de datos.

Una herramienta hereda la visibilidad del aparato que la publica: las del hogar sirven en
cualquier conversación del hogar; las de un aparato personal, solo en conversaciones privadas
de su dueño. Encima, el nivel de la herramienta pasa por `authorize` con el `Actor` del turno
(canal `agent`, techo `operate`): `sensitive` y `manage` no las usa el agente, sea quien sea.
Nunca se registran argumentos ni resultados.
"""

import logging
from typing import Any, Final

from fogar_gateway.services.authz import Actor, Decision, DenyReason, safe_authorize
from fogar_gateway.services.authz.registry import (
    HA_ENTITY_ACT,
    HA_ENTITY_ACT_DELICATE,
    HA_HOME_READ,
    TOOLS_CALL,
)
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import ADMIN_ROLES, HOME_ADMIN, MEMBER, Role
from fogar_gateway.services.tools.catalog import GatewayProvider, Provider, ToolSpec

logger = logging.getLogger(__name__)

# {"kind": "household", "role": str} | {"kind": "person", "user_id": str, "profile": str | None, "role": str}
Audience = dict[str, Any]

# Las herramientas del hogar (la tele, Home Assistant) son la casa: además del nivel, su permiso.
_HOUSE: Final = {
    "read": HA_HOME_READ, "operate": HA_ENTITY_ACT,
    "sensitive": HA_ENTITY_ACT_DELICATE, "manage": HA_ENTITY_ACT_DELICATE,
}
# Lo del gateway que no es la casa: su módulo pide sus propias acciones (`reminder_tools._require`).
_NOT_HOUSE: Final = frozenset({"reminders"})
_FALLBACK: Final = TOOLS_CALL["manage"]  # el nivel de lo que no se pudo decidir: el más alto


def decide(conversation: Conversation | None, provider: Provider, tool: ToolSpec, actor: Actor) -> Decision:
    """Can `actor` (whoever speaks in the turn) use `tool` of `provider` in `conversation`?
    Fails closed: no conversation, `confirm` or disabled by an admin, another home, a personal
    device of another person, a guest speaking (`Actor.speaker`) and any tool but those of the device
    it speaks on, a level outside the registry or any error → deny. The resource rules
    (home, owner) come first; then `authorize` decides (the agent ceiling). A gateway tool has no
    home or owner of its own: it is visible wherever the gateway serves."""
    action = _FALLBACK

    def deny(reason: DenyReason) -> Decision:
        return Decision("deny", reason, action.level, action.id)

    try:
        found = TOOLS_CALL.get(tool.level)
        if found is None:
            return deny("policy_error")
        action = found
        # `not_visible`: no es de este actor (también una herramienta desactivada: con `confirm` por
        # el aparato o por un admin desde el panel).
        if conversation is None or tool.confirm or not tool.enabled:
            return deny("not_visible")
        if not isinstance(provider, GatewayProvider):
            if provider.home_id != conversation.home_id:
                return deny("not_visible")
            if provider.user_id is not None and conversation.owner_user_id != provider.user_id:
                return deny("not_visible")
        if guest_refused(provider, actor):
            return deny("guest_speaker")
        decision = safe_authorize(actor, action)
        is_house = (
            provider.family not in _NOT_HOUSE if isinstance(provider, GatewayProvider)
            else provider.user_id is None
        )
        if decision.effect != "deny" and is_house:
            house = safe_authorize(actor, _HOUSE[action.level])
            if house.effect == "deny":
                return deny(house.reason or "policy_error")
        return decision
    except Exception as e:  # noqa: BLE001 — frontera de permisos: ante un fallo se deniega
        logger.warning("tool policy failed closed: %s", describe_error(e))
        return deny("policy_error")


def guest_refused(provider: Provider, speaker: Actor) -> bool:
    """Un invitado en un aparato (`speaker_role`) solo usa la tele y su música: las herramientas del
    mismo aparato en que habla. Nada de la casa, de personas ni de otros aparatos; y si en su turno
    pueden ir mensajes de otro aparato (`joined`), no se sabe cuál es el suyo: ninguna."""
    return speaker.speaker == "guest" and (
        isinstance(provider, GatewayProvider) or speaker.device_id is None
        or provider.id != speaker.device_id or bool(speaker.joined - {speaker.device_id})
    )


def audience_role(actor: Actor) -> Role:
    """El rol efectivo de quien habla, acotado: admin/owner solo si el aparato que originó el turno
    tiene `home:admin` (lo mismo que exige `authorize`); si no, `member`, igual que con un rol propio
    o ajustado, o si habla un invitado. Va en la `audience`."""
    if actor.speaker != "guest" and actor.kind == "person" and actor.actions is None and actor.role in ADMIN_ROLES and HOME_ADMIN in actor.scopes:
        return actor.role
    return MEMBER


def audience_for(conversation: Conversation, profile: str | None, role: Role = MEMBER) -> Audience:
    if conversation.owner_user_id is None:
        return {"kind": "household", "role": role}
    return {"kind": "person", "user_id": conversation.owner_user_id, "profile": profile, "role": role}


def audience_name(user_id: str | None) -> str:
    """El único sitio que da formato a la visibilidad/audiencia (se lo manda al plugin):
    `household` o `person:<user_id>`."""
    return "household" if user_id is None else f"person:{user_id}"


def visibility_of(provider: Provider) -> str:
    return "household" if isinstance(provider, GatewayProvider) else audience_name(provider.user_id)


def audience_key(conversation: Conversation) -> str:
    return audience_name(conversation.owner_user_id)
