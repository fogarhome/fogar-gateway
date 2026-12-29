"""
deps.py
~~~~~~~
FastAPI dependencies compartidas: quién llama (M20) y con qué permisos (5.0, #410).

- La **máquina**: `X-Admin-Token` = `ADMIN_TOKEN`. Es la CLI y la recuperación en el host del
  gateway; puede todo.
- Un **aparato**: `Authorization: Bearer <token>`, el mismo token que manda en el handshake de
  `/ws/stream`. Personal (un inicio de sesión, con su persona y su rol) o del hogar (emparejado).
  Puede lo que dicen sus scopes efectivos (`Client.scopes`): `require_scope` es el único sitio que
  los comprueba.
"""

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from typing import Any, Final, NoReturn
from uuid import uuid4

from fastapi import Depends, Header, HTTPException, Request, status
from sqlmodel import Session

from fogar_gateway.core.config import settings
from fogar_gateway.core.exceptions import ClientInactive, ClientNotFound
from fogar_gateway.core.logging import fingerprint_key
from fogar_gateway.core.network import origin_class
from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import MembershipRecord, UserRecord
from fogar_gateway.models.schemas import Client
from fogar_gateway.services.audit import audit, audit_sync, worth_recording
from fogar_gateway.services.authz import (
    ACTIONS,
    Action,
    Actor,
    Caller,
    Decision,
    Machine,
    PersonalCaller,
    Principal,
    Resource,
    actor_from_principal,
    safe_authorize,
)
from fogar_gateway.services.authz.declare import declare
from fogar_gateway.services.authz.registry import ADMIN_TOKEN_USE
from fogar_gateway.services.conversations import Conversation, ConversationService
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.openclaw.reconnecting import CONVERSATION_DELETING
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import HOME_ADMIN, MEMBER, Scope

# `Machine`, `Caller` y `PersonalCaller` viven en `services/authz` (la autorización no importa de
# `api/`); aquí se reexportan.
__all__ = ["Caller", "Machine", "PersonalCaller", "Principal"]

logger = logging.getLogger(__name__)

_UNAUTHENTICATED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="not_authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)


def admin_token_matches(given: str) -> bool:
    """`given` es el ADMIN_TOKEN: la única comprobación, para la cabecera `X-Admin-Token`
    (`current_principal`). Sin ADMIN_TOKEN configurado, nunca."""
    if not settings.ADMIN_TOKEN:
        return False
    # G-30 (#216): tiempo constante. Bytes porque compare_digest(str, str) lanza
    # TypeError con caracteres no ASCII (eso sería un 500 en vez de un 401).
    return secrets.compare_digest(given.encode("utf-8"), settings.ADMIN_TOKEN.encode("utf-8"))


def _user_and_membership(user_id: str, home_id: str) -> tuple[UserRecord, MembershipRecord] | None:
    with Session(get_engine()) as session:
        user = session.get(UserRecord, user_id)
        membership = session.get(MembershipRecord, (user_id, home_id))
    if user is None or not user.is_active or membership is None:
        return None
    return user, membership


async def _caller_from_bearer(authorization: str | None) -> Caller:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _UNAUTHENTICATED
    try:
        device, _ = await db_client.get_session(token.strip())
    except (ClientNotFound, ClientInactive):
        raise _UNAUTHENTICATED from None
    except ValueError as e:
        # C-r7-2: fila con `allowed_agents` corrupto (editada a mano): como /v1, 500 y solo el
        # tipo en el log; la credencial no es el problema.
        logger.error(f"Bearer: configuración del cliente ilegible: {describe_error(e)}")
        raise HTTPException(status_code=500, detail="internal_error") from None
    return await caller_of(device)


async def caller_of(device: Client) -> Caller:
    """El `Caller` de un aparato ya autenticado: del hogar, sin persona; personal, con su persona
    activa y su rol de ahora (si ya no la tiene, 401)."""
    if device.user_id is None:
        return Caller(device)
    found = await asyncio.to_thread(_user_and_membership, device.user_id, device.home_id)
    if found is None:
        raise _UNAUTHENTICATED
    return PersonalCaller(device, *found)


def request_trace_id(request: Request) -> str:
    """El `request_id` de la petición (`core/request_id.py`), que es su `trace_id`; sin el middleware
    (un test) se crea uno y se queda en la petición."""
    return str(request.scope.setdefault("state", {}).setdefault("request_id", str(uuid4())))


async def _audit_admin_token(request: Request, token: str | None) -> None:
    """Todo uso de la `X-Admin-Token` queda auditado (ADR §2.7): la ruta, el origen (loopback, LAN
    u otro; `unattributed` detrás de un proxy) y la huella del token, nunca el token. Con `token=None`
    es un intento con un token que no vale: deny de un `unknown` sin nada, con el origen y **sin
    huella** (de un intento fallido no se guarda nada suyo; entra en el límite de deny). Un fallo al
    auditar no cierra la puerta de recuperación: se cuenta y se loguea."""
    route = getattr(request.scope.get("route"), "path", "?")
    detail: dict[str, str] = {"origin": origin_class(request)}
    if token is None:
        actor = Actor("unknown", MEMBER, None, None, None, frozenset(), "http", request_trace_id(request))
        decision = Decision("deny", "invalid_credential", ADMIN_TOKEN_USE.level, ADMIN_TOKEN_USE.id)
    else:
        actor = actor_from_principal(Machine(), request_trace_id(request))
        decision = Decision("allow", None, ADMIN_TOKEN_USE.level, ADMIN_TOKEN_USE.id)
        detail["fp"] = fingerprint_key(token)
    await audit(
        actor, decision, resource_type="route", resource_id=f"{request.method} {route}", detail=detail
    )


async def current_principal(
    request: Request,
    x_admin_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> Principal:
    """La máquina (`X-Admin-Token`) o un usuario (`Bearer`). Un `X-Admin-Token` presente manda:
    si no vale, es 401 aunque también venga un Bearer."""
    if x_admin_token is not None:
        if not settings.ADMIN_TOKEN:
            # 503 si ADMIN_TOKEN no está configurado (evita exponerlo por accidente).
            raise HTTPException(status_code=503, detail="Admin API not configured")
        if not admin_token_matches(x_admin_token):
            await _audit_admin_token(request, None)
            raise HTTPException(status_code=401, detail="Invalid admin token")
        await _audit_admin_token(request, x_admin_token)
        return Machine()
    return await _caller_from_bearer(authorization)


async def current_caller(principal: Principal = Depends(current_principal)) -> PersonalCaller:
    """El aparato personal del token, con su persona activa y su rol en el hogar (`/auth`). Uno
    del hogar o la máquina no tienen cuenta: 401. Comparte `current_principal` con `current_actor`:
    una sola búsqueda del token por petición."""
    if not isinstance(principal, PersonalCaller):
        raise _UNAUTHENTICATED
    return principal


async def current_actor(
    request: Request, principal: Principal = Depends(current_principal)
) -> Actor:
    """El `Actor` de esta petición (ADR de autorización): el principal con el rol leído ahora y
    el `request_id` como `trace_id`."""
    return actor_from_principal(principal, request_trace_id(request))


async def _public() -> None:
    """Sin autorización a propósito (salud, identidad del gateway, emparejar, iniciar sesión, la web)."""


declare(_public, "public")
PUBLIC: Final = Depends(_public)


async def enforce(
    actor: Actor,
    action: Action,
    resource: Resource | None = None,
    *,
    not_found: str = "Conversation not found",
) -> Decision:
    """`authorize` + auditoría + el 403: un deny se audita y se lanza; `allow`/`confirm` vuelven al
    llamante. En el cable se conservan los códigos de hoy (ADR §2.5): `missing_scope` con su
    cabecera (RFC 6750) también para `insufficient_role`, `owner_only` para `owner_required` y un 404
    (`not_found`) para `not_visible`; el motivo fino solo va a la auditoría.

    Un `manage` que cambia algo NO se apunta aquí: su ruta escribe la fila en la transacción del
    cambio (`add_audit`), para que sin rastro no haya cambio."""
    decision = safe_authorize(actor, action, resource)
    in_transaction = decision.effect == "allow" and action.level == "manage" and not action.read_only
    if not in_transaction and worth_recording(actor, decision):
        await audit(
            actor, decision,
            resource_type=resource.type if resource else None, resource_id=resource.id if resource else None,
        )
    if decision.effect == "deny":
        raise _wire_error(actor, decision, not_found)
    return decision


_DELETES: Final = frozenset({"conversations.delete", "conversations.home.delete"})


async def open_conversation(
    service: ConversationService, actor: Actor, action: Action, conversation_id: str
) -> Conversation:
    """La conversación si `authorize` deja a `actor` abrirla (la máquina, todas); si no, el mismo 404
    que una que no existe (`not_visible` queda en la auditoría). El único sitio que decide quién abre
    una conversación por su id: lo usan las rutas REST, el handshake del WebSocket y `/v1`, que
    traducen el `HTTPException` a lo suyo. Una que se está eliminando se lee y se puede volver a
    eliminar; lo demás, 409 `conversation_deleting`. La abierta entra en el índice."""
    conversation = await service.get(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    await enforce(actor, action, Resource(
        "conversation", conversation.id,
        home_id=conversation.home_id, owner_user_id=conversation.owner_user_id,
        agent=conversation.agent.lower(),
    ))
    if (
        conversation.session_key in service.index.sealed
        and action.level != "read" and action.id not in _DELETES
    ):
        raise HTTPException(status_code=409, detail=CONVERSATION_DELETING)
    if actor.kind != "system":
        service.index.add(conversation)
    return conversation


def _wire_error(actor: Actor, decision: Decision, not_found: str) -> HTTPException:
    if decision.reason == "insufficient_role" and (actor.actions is not None or decision.level == "operate"):
        # Un rol propio, o hablar por el hogar con prohibiciones: volver a entrar con `home:admin` no lo arregla.
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="role_not_allowed")
    if decision.reason in ("missing_scope", "insufficient_role"):
        return missing_scope(HOME_ADMIN)  # lo único que falta a un admin es `home:admin`
    if decision.reason == "owner_required":
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="owner_only")
    if decision.reason == "not_visible":
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=not_found)
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=decision.reason)


def check(
    actor: Actor, action: Action, resource: Resource, *, not_found: str = "Conversation not found"
) -> Decision:
    """`enforce` para una ruta síncrona o su hilo, que decide sobre un recurso que acaba de leer
    (un dueño, un aparato). Un deny se apunta y se lanza como en `enforce`; un permitido vuelve sin
    apuntar: un `manage` lo escribe la ruta con `add_audit`, en la transacción del cambio. Se llama
    antes de escribir nada: el apunte del deny usa otra conexión."""
    decision = safe_authorize(actor, action, resource)
    if decision.effect == "deny":
        audit_sync(actor, decision, resource_type=resource.type, resource_id=resource.id)
        raise _wire_error(actor, decision, not_found)
    return decision


def confirmation_required() -> HTTPException:
    """409 `confirmation_required`: la misma forma que `/home/ha` (`{"code": …}`)."""
    return HTTPException(status_code=409, detail={"code": "confirmation_required"})


def require(action: Action) -> Callable[..., Awaitable[Decision]]:
    """La dependencia de una ruta que exige `action` (ADR de autorización): el 403 con su motivo y la
    fila de auditoría.

    `require` es para lo que se decide sin preguntar: un `confirm` nunca pasa como allow (409
    `confirmation_required`), y un acto `sensitive` no se registra aquí: su ruta usa `enforce` y
    trata el `confirm` ella misma (como `ha_control_routes`)."""
    if action.level == "sensitive" and not action.read_only:
        raise ValueError(f"{action.id}: un acto sensible usa `enforce` y trata el confirm")

    async def dependency(actor: Actor = Depends(current_actor)) -> Decision:
        decision = await enforce(actor, action)
        if decision.effect != "allow":
            raise confirmation_required()
        return decision

    declare(dependency, "gate", action)
    return dependency


def gate(action: str | Action) -> Any:
    """`Depends(require(...))` de una ruta, con el id de la acción (o la acción): el único modo de
    proteger una ruta con `authorize`, igual en todas (un `manage` lo escribe la ruta con `add_audit`)."""
    return Depends(require(ACTIONS[action] if isinstance(action, str) else action))


def declares(*actions: Action) -> Callable[..., Awaitable[None]]:
    """Solo la declaración: para un WebSocket (su handshake llama a `authorize` con estas acciones; no
    hay `Request` donde construir un `Actor` como dependencia) y para la ruta que decide ella misma
    con `enforce`/`authorize` (un `confirm`, una política por entidad)."""

    async def dependency() -> None:
        return None

    declare(dependency, "gate", *actions)
    return dependency


def sees(action: Action, *, audited: bool = False) -> Callable[..., Awaitable[bool]]:
    """Como `require`, pero para filtrar: devuelve si `action` está permitida, sin 403 (la ruta
    recorta lo que no puede ver). Un permitido que importa se audita si `audited`; lo que se recorta
    no deja fila (un aparato del hogar que lista cada pocos minutos llenaría la auditoría)."""

    async def dependency(actor: Actor = Depends(current_actor)) -> bool:
        decision = safe_authorize(actor, action)
        if audited and decision.effect == "allow" and worth_recording(actor, decision):
            await audit(actor, decision)
        return decision.effect == "allow"

    declare(dependency, "filter", action)
    return dependency


MISSING_SCOPE: Final = "missing_scope"


def missing_scope(scope: str) -> HTTPException:
    """403 `missing_scope`, con el scope que falta en `WWW-Authenticate` (RFC 6750)."""
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=MISSING_SCOPE,
        headers={"WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{scope}"'},
    )


def require_scope(scope: Scope) -> Callable[..., Awaitable[Principal]]:
    """La dependencia de una ruta que exige `scope` (#410): la máquina siempre; un aparato, si lo
    tiene entre sus efectivos (lo concedido ∩ el tope de hoy). La visibilidad de M20 se aplica
    además, en cada ruta."""

    async def dependency(
        request: Request, principal: Principal = Depends(current_principal)
    ) -> Principal:
        if isinstance(principal, Caller) and scope not in principal.device.scopes:
            await _scope_denied(request, principal, scope)
        return principal

    return dependency


async def _scope_denied(request: Request, principal: Caller, scope: str) -> NoReturn:
    """El deny de la puerta del canal queda apuntado (acción `scope.<scope>`; el nivel no aplica:
    no hay acción todavía) y sale el 403 `missing_scope` de siempre."""
    actor = actor_from_principal(principal, request_trace_id(request))
    await audit(actor, Decision("deny", "missing_scope", "read", f"scope.{scope}"))
    raise missing_scope(scope)


def require_any_scope(*scopes: Scope) -> Callable[..., Awaitable[Principal]]:
    """Como `require_scope`, pero basta con tener alguno de `scopes` (#464); si no, 403
    `missing_scope` con el primero."""

    async def dependency(
        request: Request, principal: Principal = Depends(current_principal)
    ) -> Principal:
        if isinstance(principal, Caller) and not any(s in principal.device.scopes for s in scopes):
            await _scope_denied(request, principal, scopes[0])
        return principal

    return dependency

