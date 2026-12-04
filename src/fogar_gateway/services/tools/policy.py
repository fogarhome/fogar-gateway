"""Permisos de las herramientas de los aparatos (#480): puro, sin red ni base de datos.

Una herramienta hereda la visibilidad del aparato que la publica: las del hogar sirven en
cualquier conversación del hogar; las de un aparato personal, solo en conversaciones privadas
de su dueño. Nunca se registran argumentos ni resultados.
"""

import logging
from typing import Any

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.tools.catalog import ToolSpec

logger = logging.getLogger(__name__)

# {"kind": "household"} | {"kind": "person", "user_id": str, "profile": str | None}
Audience = dict[str, Any]


def may_use(conversation: Conversation | None, provider: Client, tool: ToolSpec) -> bool:
    """Falla cerrado: sin conversación, `confirm`, otro hogar o cualquier error → False."""
    try:
        if conversation is None or tool.confirm:
            return False
        if provider.home_id != conversation.home_id:
            return False
        if provider.user_id is None:
            return True
        return conversation.owner_user_id == provider.user_id
    except Exception as e:  # noqa: BLE001 — frontera de permisos: ante un fallo se deniega
        logger.warning("tool policy failed closed: %s", describe_error(e))
        return False


def audience_for(conversation: Conversation, profile: str | None) -> Audience:
    if conversation.owner_user_id is None:
        return {"kind": "household"}
    return {"kind": "person", "user_id": conversation.owner_user_id, "profile": profile}


def audience_name(user_id: str | None) -> str:
    """El único sitio que da formato a la visibilidad/audiencia (se lo manda al plugin):
    `household` o `person:<user_id>`."""
    return "household" if user_id is None else f"person:{user_id}"


def visibility_of(provider: Client) -> str:
    return audience_name(provider.user_id)


def audience_key(conversation: Conversation) -> str:
    return audience_name(conversation.owner_user_id)
