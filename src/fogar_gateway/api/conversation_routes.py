"""
conversation_routes.py
~~~~~~~~~~~~~~~~~~~~~~
/conversations — conversaciones (M19). Auth (M20): la máquina (`X-Admin-Token`) las ve
todas; un usuario (Bearer, cualquier rol) ve las del hogar y las suyas, nunca las privadas de otro,
y las que crea son suyas (de su dispositivo).

  GET  /conversations                — lista (filtro `client_id`; las archivadas, solo con
                                             `archived=true`), la última en hablarse
                                             primero, sin las del día vacías; el título, de OpenClaw
                                             (caché de TITLES_TTL_S; si no responde, null)
  GET  /conversations/{id}/messages  — lo dicho, de `chat.history` (`limit`, 200 por defecto);
                                             503 `orchestrator_unavailable` sin OpenClaw
  POST /conversations                — conversación nueva del usuario, de su dispositivo
                                             (agente validado como en el handshake); la máquina,
                                             403 `user_required`
  GET  /conversations/agents         — los agentes con los que quien llama puede empezar
                                             una y el que tocaría sin elegir (para su selector)

Grupos: los de OpenClaw (`category` de cada sesión y su catálogo `sessions.groups.*`), la única
fuente de verdad; el gateway no guarda ninguno. El catálogo es de todo OpenClaw, no de cada persona.

  GET    /conversations/groups          — el catálogo, en su orden
  POST   /conversations/groups          — crea uno vacío (`{name}`)
  PATCH  /conversations/groups/{name}   — lo renombra (`{name}`) y con él sus sesiones (manage)
  DELETE /conversations/groups/{name}   — lo borra; sus sesiones quedan sin grupo (manage)
  PUT    /conversations/{id}/group      — `{group}` (null = sin grupo) de una que se ve

  DELETE /conversations/{id}            — la elimina, también en OpenClaw (204; 502/503 si no)
  PUT, DELETE /conversations/{id}/archive — la saca de la lista o la devuelve (204, solo en Fogar)

Chat por HTTP (5.0, #412; lo que pasa después llega por `GET /events`):

  GET    /conversations/{id}                     — la conversación con su turno en curso, sus
                                                   pendientes y `as_of`; con `messages=N`,
                                                   también sus N últimos mensajes
  POST   /conversations/{id}/messages            — escribe (`interrupt`: enviar ahora) → 202
                                                   `{message_id}` en cuanto OpenClaw lo acepta
  DELETE /conversations/{id}/messages/{msg_id}   — quita un pendiente (204; 404 si ya no lo es)
  POST   /conversations/{id}/cancel              — para el turno en curso (o el siguiente sin
                                                   empezar), para todos; con `turn_id`, solo
                                                   ese turno si sigue abierto

El gateway no guarda texto: títulos y mensajes se leen de OpenClaw en cada petición y nunca se
registran en el log.
"""

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError
from starlette.background import BackgroundTask
from starlette.requests import ClientDisconnect

from fogar_gateway.api.deps import (
    Caller,
    Principal,
    current_actor,
    current_principal,
    declares,
    enforce,
    gate,
    open_conversation,
    require_scope,
)
from fogar_gateway.core.agent_policy import AgentPolicyError, agent_permitted, resolve_agent
from fogar_gateway.core.body_limit import MAX_BODY_BYTES
from fogar_gateway.core.config import settings
from fogar_gateway.core.exceptions import ClientInactive, ClientNotFound
from fogar_gateway.core.slots import Slots
from fogar_gateway.core.streaming import ClosingStreamingResponse
from fogar_gateway.models.admin_schemas import (
    CancelTurn,
    ClientIdFilter,
    ConversationAgents,
    ConversationCreate,
    ConversationGroups,
    ConversationIdPath,
    ConversationLive,
    ConversationMessage,
    ConversationMessages,
    ConversationOpened,
    ConversationResponse,
    GroupCreate,
    GroupRename,
    GroupSet,
    HistoryLimit,
    MessageCreate,
    OpenMessages,
)
from fogar_gateway.models.schemas import ClientConfig
from fogar_gateway.services import events as ev
from fogar_gateway.services.attachments import (
    IMAGE_TYPES,
    NOT_ALLOWED,
    NOT_DELIVERED,
    PENDING,
    TOO_LARGE,
    Attachment,
    AttachmentError,
    accept,
    find_stored,
    is_reply_source,
    served_type,
)
from fogar_gateway.services.audit import audit_required
from fogar_gateway.services.authz import ACTIONS, Action, Actor, Decision, Resource
from fogar_gateway.services.authz.model import speaker_role_of
from fogar_gateway.services.channel import ChannelSubscriber, RunInfo
from fogar_gateway.services.conversation_deletion import AGENT_LEAVING
from fogar_gateway.services.conversations import (
    Conversation,
    ConversationClientMissing,
    ConversationRow,
    history_messages,
)
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.openclaw.client import (
    MESSAGE_TOO_LARGE_ERROR,
    OrchestratorRequestError,
)
from fogar_gateway.services.openclaw.failures import ORCHESTRATOR_ERROR
from fogar_gateway.services.openclaw.reconnecting import CONVERSATION_DELETING
from fogar_gateway.services.orchestration import OrchestratorError
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import CONVERSATIONS_READ, CONVERSATIONS_WRITE

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/conversations")
_READ_ACTION, _WRITE_ACTION = ACTIONS["conversations.read"], ACTIONS["conversations.write"]
_DELETE_ACTION, _DELETE_HOME_ACTION = (
    ACTIONS["conversations.delete"], ACTIONS["conversations.home.delete"]
)
_READ, _WRITE = gate(_READ_ACTION), gate(_WRITE_ACTION)


def _utc(value: datetime) -> datetime:
    """SQLite devuelve las fechas sin zona; se guardan en UTC y así salen (con su `+00:00`)."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _response(
    row: ConversationRow, title: str | None = None, group: str | None = None
) -> ConversationResponse:
    r = row.record
    return ConversationResponse(
        id=r.id,
        client_id=r.client_id,
        client_name=row.client_name,
        agent=r.agent.lower(),
        kind=r.kind,
        day=r.day,
        created_at=_utc(r.created_at),
        last_turn_at=_utc(r.last_turn_at) if r.last_turn_at is not None else None,
        turn_count=r.turn_count,
        title=title,
        group=group,
        owner_user_id=r.owner_user_id,
        archived=r.archived_at is not None,
        deleting=r.deleting_at is not None,
    )


def _visible_to(principal: Principal) -> tuple[str, str | None] | None:
    if isinstance(principal, Caller):
        return principal.device.home_id, principal.device.user_id
    return None  # la máquina


async def _caller_config(caller: Caller) -> ClientConfig:
    try:
        _, config = await db_client.revalidate(caller.device.key_hash)
    except (ClientNotFound, ClientInactive):  # retirado entre medias
        raise HTTPException(status_code=401, detail="not_authenticated") from None
    return config


@router.get("", response_model=list[ConversationResponse], dependencies=[_READ])
async def list_conversations(
    request: Request,
    client_id: ClientIdFilter = None,
    archived: bool = False,
    principal: Principal = Depends(require_scope(CONVERSATIONS_READ)),
) -> list[ConversationResponse]:
    rows = await request.app.state.conversations.list_rows(
        client_id, archived=archived, visible_to=_visible_to(principal),
        agents=principal.device.agents if isinstance(principal, Caller) else None,
    )
    cache = request.app.state.conversation_titles
    titles = await cache.get(request.app.state.openclaw) if rows else {}
    groups = cache.groups if rows else {}
    return [
        _response(row, titles.get(key := row.record.session_key.lower()), groups.get(key))
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Grupos (antes de `/{conversation_id}`: «groups» no es una conversación)
# ---------------------------------------------------------------------------


# Por qué no se puede ver un archivo de un mensaje (docs/client-protocol.md §16).
_FILE_FAILURES = {
    TOO_LARGE: 413, NOT_ALLOWED: 422, PENDING: 409, NOT_DELIVERED: 404,
    "attachment_deleted": 410, "attachment_expired": 410,
}


def _orchestrator_failure(e: OrchestratorRequestError) -> HTTPException:
    code = str(e)  # estable: orchestrator_unavailable | _disconnected | _error, o uno de un archivo
    status_code = _FILE_FAILURES.get(code, 502 if code == ORCHESTRATOR_ERROR else 503)
    return HTTPException(status_code=status_code, detail=code)


async def _openclaw(request: Request, method: str, params: dict) -> dict:
    try:
        result: dict = await request.app.state.openclaw.request(method, params)
    except OrchestratorRequestError as e:
        raise _orchestrator_failure(e) from None
    return result


def _group_names(payload: dict) -> list[str]:
    """Los nombres de `groups: [{name, position}]`, en su orden."""
    groups = payload.get("groups")
    if not isinstance(groups, list):
        return []
    rows = [g for g in groups if isinstance(g, dict) and isinstance(g.get("name"), str)]
    rows.sort(key=lambda g: g["position"] if isinstance(g.get("position"), int) else len(rows))
    return [g["name"] for g in rows]


async def _groups(request: Request) -> list[str]:
    return _group_names(await _openclaw(request, "sessions.groups.list", {}))


# Cualquier aparato con `conversations:write` crea grupos en el catálogo de todo OpenClaw: un tope
# para que nadie lo llene (solo un admin puede limpiarlo). `app.state.groups_lock` hace que mirarlo y
# crear sea uno (un solo proceso por base de datos).
MAX_GROUPS = 100


async def _room_for(request: Request, name: str) -> None:
    names = await _groups(request)
    if name not in names and len(names) >= MAX_GROUPS:
        raise HTTPException(status_code=409, detail="too_many_groups")


async def _existing_group(request: Request, name: str) -> list[str]:
    names = await _groups(request)
    if name not in names:
        raise HTTPException(status_code=404, detail="group_not_found")
    return names


@router.get(
    "/groups", response_model=ConversationGroups,
    dependencies=[gate("conversations.groups.read"), Depends(require_scope(CONVERSATIONS_READ))],
)
async def list_groups(request: Request) -> ConversationGroups:
    return ConversationGroups(groups=await _groups(request))


@router.post(
    "/groups", response_model=ConversationGroups, status_code=status.HTTP_201_CREATED,
    dependencies=[gate("conversations.groups.create"), Depends(require_scope(CONVERSATIONS_WRITE))],
)
async def create_group(body: GroupCreate, request: Request) -> ConversationGroups:
    """Añade el nombre sin tocar los demás (uno que ya existe se queda como está)."""
    async with request.app.state.groups_lock:  # mirar el tope y crear, sin otra creación en medio
        await _room_for(request, body.name)
        await _openclaw(request, "sessions.groups.create", {"name": body.name})
    return ConversationGroups(groups=await _groups(request))  # su respuesta, sin comprobar


@router.patch("/groups/{name:path}", response_model=ConversationGroups)
async def rename_group(
    name: str,
    body: GroupRename,
    request: Request,
    principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE)),
    decision: Decision = gate("conversations.groups.rename"),
    actor: Actor = Depends(current_actor),
) -> ConversationGroups:
    """OpenClaw cambia también la `category` de todas sus sesiones. 409 `group_exists` si el
    nombre nuevo ya es otro grupo (juntarlos no se decide aquí)."""
    names = await _existing_group(request, name)
    if body.name != name and body.name in names:
        raise HTTPException(status_code=409, detail="group_exists")
    await audit_required(actor, decision, resource_type="conversation_group")  # sin el nombre
    result = await _openclaw(request, "sessions.groups.rename", {"name": name, "to": body.name})
    request.app.state.conversation_titles.group_renamed(name, body.name)
    return ConversationGroups(groups=_group_names(result))


@router.delete("/groups/{name:path}", response_model=ConversationGroups)
async def delete_group(
    name: str,
    request: Request,
    principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE)),
    decision: Decision = gate("conversations.groups.delete"),
    actor: Actor = Depends(current_actor),
) -> ConversationGroups:
    """Sus sesiones (de Fogar o no) quedan sin grupo."""
    await _existing_group(request, name)
    await audit_required(actor, decision, resource_type="conversation_group")
    result = await _openclaw(request, "sessions.groups.delete", {"name": name})
    request.app.state.conversation_titles.group_renamed(name, None)
    return ConversationGroups(groups=_group_names(result))


@router.put(
    "/{conversation_id}/group", response_model=GroupSet,
    dependencies=[gate("conversations.group.set")],
)
async def set_conversation_group(
    conversation_id: ConversationIdPath,
    body: GroupSet,
    request: Request,
    principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE)),
    actor: Actor = Depends(current_actor),
) -> GroupSet:
    """Solo una conversación que quien llama ve (la privada de otro: el 404 de siempre). El
    `sessions.patch` lo arma el gateway con solo `key` y `category`; un grupo nuevo entra solo
    en el catálogo de OpenClaw."""
    conversation = await _conversation(
        request, actor, ACTIONS["conversations.group.set"], conversation_id
    )
    async with request.app.state.groups_lock:  # un grupo nuevo entraría en el catálogo
        if body.group is not None:
            await _room_for(request, body.group)
        await _openclaw(
            request, "sessions.patch", {"key": conversation.session_key, "category": body.group}
        )
    request.app.state.conversation_titles.group_set(conversation.session_key.lower(), body.group)
    return body


@router.get("/agents", response_model=ConversationAgents, dependencies=[_READ])
async def get_conversation_agents(
    request: Request, principal: Principal = Depends(require_scope(CONVERSATIONS_READ))
) -> ConversationAgents:
    """Los del roster de OpenClaw que quien llama puede usar (`allowed_agents` de su dispositivo;
    la máquina, todos) y el de la cascada. Sin roster (OpenClaw sin conectar), su
    `allowed_agents` (o ninguno). Mismas reglas que el POST."""
    # La máquina no tiene dispositivo: la cascada sin la política de ningún cliente.
    config = await _caller_config(principal) if isinstance(principal, Caller) else None
    info = request.app.state.openclaw.gateway_info
    allowed = config.allowed_agents if config is not None else None
    if info is not None:
        denied = config.denied_agents if config is not None else ()
        agents = [a for a in info.agents if agent_permitted(a, allowed, denied)]
    else:
        agents = list(allowed or [])
    try:
        default: str | None = resolve_agent(requested=None, client_config=config, gateway_info=info)
    except AgentPolicyError:
        default = None  # el de la cascada no está permitido: hay que elegir
    return ConversationAgents(agents=agents, default=default)


@router.get(
    "/{conversation_id}/messages", response_model=ConversationMessages, dependencies=[_READ]
)
async def get_conversation_messages(
    conversation_id: ConversationIdPath,
    request: Request,
    limit: HistoryLimit = 200,
    before: str | None = Query(default=None, min_length=1, max_length=200),
    principal: Principal = Depends(require_scope(CONVERSATIONS_READ)),
    actor: Actor = Depends(current_actor),
) -> ConversationMessages:
    conversation = await _conversation(request, actor, _READ_ACTION, conversation_id)
    messages, has_more = await _history(
        request, conversation, _HISTORY_WINDOW if before else limit
    )
    if before is not None:
        # shortcut: chat.history no tiene `before`; se recorta una ventana de las últimas
        # _HISTORY_WINDOW. Más atrás, 404: si hace falta, paginar con su `cursor`.
        index = next((i for i, m in enumerate(messages) if m["id"] == before), None)
        if index is None:
            raise HTTPException(status_code=404, detail="message_not_found")
        has_more = has_more or index > limit
        messages = messages[max(0, index - limit) : index]
    return ConversationMessages(
        conversation_id=conversation.id,
        messages=[ConversationMessage(**m) for m in messages],
        has_more=has_more,
    )


_HISTORY_WINDOW = 1000  # el tope de `chat.history`


async def _history(
    request: Request, conversation: Conversation, limit: int
) -> tuple[list[dict], bool]:
    """Lo último dicho (`chat.history`) y si hay más atrás; 503/502 con el código de OpenClaw."""
    payload = await _openclaw(
        request, "chat.history", {"sessionKey": conversation.session_key, "limit": limit}
    )
    going = _going(request, conversation)
    return history_messages(payload.get("messages"), going), bool(payload.get("hasMore"))


def _going(request: Request, conversation: Conversation) -> set[str]:
    """Los runs de la conversación que aún no han acabado: sus archivos pueden estar en camino."""
    channel = request.app.state.channel_hub.get(conversation.session_key)
    return channel.going if channel is not None else set()


@router.post(
    "", response_model=ConversationResponse, status_code=status.HTTP_201_CREATED,
    dependencies=[_WRITE],
)
async def create_conversation(
    body: ConversationCreate,
    request: Request,
    principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE)),
) -> ConversationResponse:
    if not isinstance(principal, Caller):
        # Una conversación es de un dispositivo (M20): la máquina no tiene ninguno.
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user_required")
    client_id, config = principal.device.id, await _caller_config(principal)  # de su dispositivo
    try:
        agent = resolve_agent(
            requested=body.agent,
            client_config=config,
            gateway_info=request.app.state.openclaw.gateway_info,
        )
    except AgentPolicyError as e:
        raise HTTPException(status_code=422, detail=f"agent_{e.kind}") from None
    service = request.app.state.conversations
    try:
        conversation = await service.create(client_id, agent)
    except ConversationClientMissing:  # su dispositivo, retirado entre medias
        raise HTTPException(status_code=401, detail="not_authenticated") from None
    row = await service.row(conversation.id)
    if row is None:  # borrada entre medias (su usuario, con sus conversaciones)
        raise HTTPException(status_code=401, detail="not_authenticated")
    response = _response(row)
    if body.message is not None:
        # Si el envío falla, su error (la conversación ya existe y sale en la lista).
        response.message_id = await _send(
            request, principal, config, conversation, body.message, speaker_role=body.speaker_role
        )
    return response


# ---------------------------------------------------------------------------
# Chat por HTTP (5.0, #412)
# ---------------------------------------------------------------------------


def _device(principal: Principal) -> Caller:
    if not isinstance(principal, Caller):
        # Escribir, quitar y parar son de un aparato (M20): la máquina no tiene ninguno.
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user_required")
    return principal


async def _conversation(
    request: Request, actor: Actor, action: Action, conversation_id: str
) -> Conversation:
    """La conversación si `authorize` deja a quien llama verla (la máquina, todas; `not_visible`
    queda en la auditoría); si no, el mismo 404 que una que no existe."""
    return await open_conversation(request.app.state.conversations, actor, action, conversation_id)


async def _archive(
    request: Request, principal: Principal, actor: Actor, conversation_id: str, archived: bool
) -> None:
    """Quien puede escribir en ella (`speaks_for_home` incluido). En una del hogar vale para todos."""
    _device(principal)
    conversation = await _conversation(request, actor, _WRITE_ACTION, conversation_id)
    if await request.app.state.conversations.set_archived(conversation.id, archived):
        request.app.state.events.publish_conversation(
            "conversation_archived" if archived else "conversation_unarchived", conversation
        )


@router.put(
    "/{conversation_id}/archive", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_WRITE]
)
async def archive_conversation(
    conversation_id: ConversationIdPath,
    request: Request,
    principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE)),
    actor: Actor = Depends(current_actor),
) -> None:
    """Fuera de la lista, sin parar nada: vuelve al escribir una persona en ella."""
    await _archive(request, principal, actor, conversation_id, True)


@router.delete(
    "/{conversation_id}/archive", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_WRITE]
)
async def unarchive_conversation(
    conversation_id: ConversationIdPath,
    request: Request,
    principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE)),
    actor: Actor = Depends(current_actor),
) -> None:
    await _archive(request, principal, actor, conversation_id, False)


@router.delete(
    "/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(declares(_DELETE_ACTION, _DELETE_HOME_ACTION))],
)
async def delete_conversation(
    conversation_id: ConversationIdPath,
    request: Request,
    principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE)),
    actor: Actor = Depends(current_actor),
) -> None:
    """Definitivo, también en OpenClaw (`services/conversation_deletion.py`). Una privada, solo su
    dueño; una de la casa, quien tenga el permiso. La acción apuntada dice cuál era."""
    _device(principal)
    conversation = await _conversation(request, actor, _DELETE_ACTION, conversation_id)
    action = _DELETE_ACTION if conversation.owner_user_id is not None else _DELETE_HOME_ACTION
    decision = await enforce(actor, action, Resource(
        "conversation", conversation.id, home_id=conversation.home_id,
        owner_user_id=conversation.owner_user_id, agent=conversation.agent,
    ))
    failure = await request.app.state.conversation_deletion.delete(
        conversation,
        lambda: audit_required(
            actor, decision, resource_type="conversation", resource_id=conversation.id,
            conversation_id=conversation.id,
        ),
    )
    if failure is not None:
        code = {ORCHESTRATOR_ERROR: 502, AGENT_LEAVING: 409}.get(failure, 503)
        raise HTTPException(status_code=code, detail=failure)


async def _send(
    request: Request,
    caller: Caller,
    config: ClientConfig,
    conversation: Conversation,
    text: str,
    *,
    interrupt: bool = False,
    speak: bool = False,
    dictation_id: str | None = None,
    attachments: Sequence[Attachment] = (),
    speaker_role: str | None = None,
) -> str:
    """Manda `text` al canal de la conversación como un `send` del WebSocket y devuelve su
    `message_id` (el `runId` del ack). El emisor es el adaptador del `/events` del aparato, o
    uno transitorio suscrito hasta el ack. Sin `await` entre crear el canal y suscribirse."""
    if not text.strip() and not attachments:
        raise HTTPException(status_code=422, detail="empty_message")
    # Con la configuración de esta petición: la del `/events` abierto puede ser la de antes.
    if not ev.agent_allowed(config, conversation.session_key):
        raise HTTPException(status_code=403, detail="agent_not_permitted")
    hub = request.app.state.channel_hub
    try:
        channel = hub.get_or_create(conversation)
    except OrchestratorError as e:  # se empezó a eliminar durante la petición
        raise HTTPException(status_code=409, detail=str(e)) from None
    device = request.app.state.events.device(caller.device.id)
    sender: ChannelSubscriber | None = device.attach(channel) if device is not None else None
    transient: ev.TransientSender | None = None
    if sender is None:
        transient = ev.TransientSender(caller.device, config, conversation.id)
        if not channel.subscribe(transient):
            raise HTTPException(status_code=503, detail="not_sent")
        sender = transient
    try:
        try:
            # Detrás de un /v1 en marcha (`send_exclusive`) espera su turno: con tope.
            async with asyncio.timeout(settings.TURN_TIMEOUT_S):
                result = await channel.send_user_message(
                    sender, text, interrupt=interrupt, attachments=attachments,
                    speaker_role=speaker_role_of(speaker_role, personal=caller.device.user_id is not None),
                )
        except TimeoutError:
            raise HTTPException(status_code=503, detail="turn_timeout") from None
    finally:
        if transient is not None:
            channel.unsubscribe(transient)
            hub.drop_if_idle(channel.session_key, channel)
    if isinstance(result, RunInfo):
        pairing = getattr(request.app.state, "vocabulary_pairing", None)
        if pairing is not None and text.strip():  # G2: the dictation this answers, learned from in the background
            pairing.message_sent(caller.device, text, dictation_id)
        if speak and device is not None:
            device.mark_speak(result.run_id, channel)  # 5c: su respuesta suena por su /events
        return result.run_id
    if result == CONVERSATION_DELETING:
        raise HTTPException(status_code=409, detail=result)
    if isinstance(result, str):  # OpenClaw no lo aceptó: su código estable
        raise HTTPException(status_code=413 if result == MESSAGE_TOO_LARGE_ERROR else 502, detail=result)
    raise HTTPException(status_code=503, detail="not_sent")  # el canal se cerraba


@router.get(
    "/{conversation_id}", response_model=ConversationOpened | ConversationLive,
    dependencies=[_READ],
)
async def get_conversation(
    conversation_id: ConversationIdPath,
    request: Request,
    messages: OpenMessages = None,
    principal: Principal = Depends(require_scope(CONVERSATIONS_READ)),
    actor: Actor = Depends(current_actor),
) -> ConversationLive:
    """Con `messages=N`, también sus N últimos mensajes: abrir un chat en una sola petición."""
    conversation = await _conversation(request, actor, _READ_ACTION, conversation_id)
    row = await request.app.state.conversations.row(conversation.id)
    if row is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    # Su configuración (avisos, agentes): la máquina lo ve todo.
    config = await _caller_config(principal) if isinstance(principal, Caller) else None
    # Sin await desde aquí: el estado y `as_of` son del mismo instante.
    me = principal.device.id if isinstance(principal, Caller) else ""
    channel = request.app.state.channel_hub.get(conversation.session_key)
    turn = channel.current_turn if channel is not None else None
    if turn is not None and turn.origin == "push" and config is not None:
        if not ev.push_shown(config, turn.session_key or conversation.session_key):
            turn = None  # como por /events: un aviso que este aparato no recibe
    live_turn = None
    if turn is not None and turn.cancel_reason is None:
        live_turn = {
            **ev.turn_payload(turn, me), "text": turn.text,
            "steps": [step.message(turn.id) for step in turn.steps.snapshot()],
        }
    pending = [ev.message_payload(m, me) for m in channel.pending_messages()] if channel else []
    live = {"turn": live_turn, "pending": pending, "as_of": ev.current_id()}
    # El historial, SIEMPRE después de `as_of`: el cliente descarta los eventos con id <= as_of y
    # aplica los posteriores sobre el historial. Al revés, una respuesta que acabase entre las dos
    # lecturas no estaría ni en el historial ni en los eventos que quedan.
    if messages is not None:
        said, has_more = await _history(request, conversation, messages)
        live |= {"messages": said, "has_more": has_more}
    # Lo último: si la caché caducó, su lectura empieza detrás del historial, sin competir con él.
    title, group = request.app.state.conversation_titles.known(
        request.app.state.openclaw, row.record.session_key.lower()
    )
    fields = {**_response(row, title, group).model_dump(), **live}
    return ConversationLive(**fields) if messages is None else ConversationOpened(**fields)


# A body over MAX_BODY_BYTES (only files make one) needs a slot, from there to OpenClaw's ack; a
# download, until it is sent. About 70 MiB each at the most (measured) and 6 MiB each.
_uploads, _downloads = Slots(total=4, each=2), Slots(total=8, each=2)
BODY_TIMEOUT_S = 120.0  # 9 MiB at under 1 Mbit/s
MAX_BODY_PARTS = 1000
_JSON_STRING = re.compile(rb'"[^"\\]*+(?:\\.[^"\\]*+)*+"?', re.DOTALL)


def _who(principal: Principal) -> str:
    if isinstance(principal, Caller):
        return principal.device.user_id or principal.device.id
    return "machine"


async def _download_slot(
    principal: Principal = Depends(require_scope(CONVERSATIONS_READ)),
) -> AsyncIterator[None]:
    async with _downloads.hold(_who(principal)):  # given back once the response is sent
        yield


async def _read_body(request: Request, who: str, held: AsyncExitStack) -> bytes:
    """The body, in at most BODY_TIMEOUT_S. Past MAX_BODY_BYTES it goes on with a slot of
    `_uploads`, left in `held`: a small message never waits for one."""
    chunks: list[bytes] = []
    size = 0
    waited = False
    try:
        async with asyncio.timeout(BODY_TIMEOUT_S):
            async for chunk in request.stream():
                chunks.append(chunk)
                size += len(chunk)
                if size > MAX_BODY_BYTES and not waited:
                    waited = True
                    await held.enter_async_context(_uploads.hold(who))
    except ClientDisconnect:
        raise HTTPException(status_code=400, detail="client_disconnected") from None
    except TimeoutError:
        raise HTTPException(status_code=408, detail="body_timeout") from None
    return b"".join(chunks)


def _invalid(kind: str, message: str) -> RequestValidationError:
    return RequestValidationError([{"type": kind, "loc": ("body",), "msg": message}])


def _parse_message(raw: bytes) -> tuple[MessageCreate, list[Attachment]]:
    """In a thread: a large body takes a while. Its parts (the commas outside its strings) are
    counted first: hundreds of thousands of them cost seconds and gigabytes in Pydantic's errors."""
    if raw.count(b",") > MAX_BODY_PARTS:
        # A part has two strings at the most, so a body with more strings than these is over anyway.
        bare = _JSON_STRING.sub(b"", raw, count=3 * MAX_BODY_PARTS)
        if bare.count(b",") > MAX_BODY_PARTS:
            raise _invalid("too_many_parts", "Too many items or fields")
    try:
        data = json.loads(raw)  # like FastAPI: it takes a BOM, which Pydantic's parser does not
    except (ValueError, RecursionError):
        raise _invalid("json_invalid", "JSON decode error") from None
    try:
        body = MessageCreate.model_validate(data)
    except ValidationError as e:
        raise RequestValidationError([
            {**error, "loc": ("body", *error["loc"])}
            for error in e.errors(include_url=False, include_input=False)
        ]) from None
    if len(body.text.encode(errors="surrogatepass")) > MAX_BODY_BYTES:  # only the files get the larger cap
        raise HTTPException(status_code=413, detail="request body too large")
    try:
        return body, accept(body.attachments)
    except AttachmentError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None


@router.post(
    "/{conversation_id}/messages", status_code=status.HTTP_202_ACCEPTED, dependencies=[_WRITE]
)
async def post_message(
    conversation_id: ConversationIdPath,
    request: Request,
    principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE)),
    actor: Actor = Depends(current_actor),
) -> JSONResponse:
    """The body is read here and not as a parameter: FastAPI would read it before knowing who asks."""
    _device(principal)
    await _conversation(request, actor, _WRITE_ACTION, conversation_id)
    async with AsyncExitStack() as held:
        raw = await _read_body(request, _who(principal), held)
        body, attachments = await asyncio.to_thread(_parse_message, raw)
        del raw
        # Again, as it stands now: the body may have taken minutes to arrive.
        principal = await require_scope(CONVERSATIONS_WRITE)(
            request, await current_principal(request, None, request.headers.get("authorization"))
        )
        caller = _device(principal)
        actor = await current_actor(request, principal)
        conversation = await _conversation(request, actor, _WRITE_ACTION, conversation_id)
        config = await _caller_config(caller)
        message_id = await _send(
            request, caller, config, conversation, body.text, interrupt=body.interrupt,
            speak=body.speak, dictation_id=body.dictation_id, attachments=attachments,
                speaker_role=body.speaker_role,
        )
    return JSONResponse({"message_id": message_id}, status_code=status.HTTP_202_ACCEPTED)


@router.delete(
    "/{conversation_id}/messages/{message_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_WRITE],
)
async def withdraw_message(
    conversation_id: ConversationIdPath,
    message_id: ConversationIdPath,
    request: Request,
    principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE)),
    actor: Actor = Depends(current_actor),
) -> Response:
    _device(principal)
    conversation = await _conversation(request, actor, _WRITE_ACTION, conversation_id)
    channel = request.app.state.channel_hub.get(conversation.session_key)
    if channel is None or not await channel.withdraw(message_id):
        raise HTTPException(status_code=404, detail="not_pending")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{conversation_id}/cancel", dependencies=[_WRITE])
async def cancel_turn(
    conversation_id: ConversationIdPath,
    request: Request,
    body: CancelTurn | None = None,
    principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE)),
    actor: Actor = Depends(current_actor),
) -> dict:
    """Como el `cancel` del WebSocket: el turno abierto para todos o, sin turno abierto, el
    siguiente run cuyo turno aún no empezó. `{"cancelled": false}` si no había nada. Con
    `turn_id`, solo ese turno: si ya no es el abierto, nada («Enviar ahora» no para el
    mensaje que quería enviar si el turno acabó justo antes)."""
    _device(principal)
    conversation = await _conversation(request, actor, _WRITE_ACTION, conversation_id)
    channel = request.app.state.channel_hub.get(conversation.session_key)
    if channel is None:
        return {"cancelled": False}
    current = channel.current_turn
    if body is not None and body.turn_id is not None:
        if current is None or current.id != body.turn_id:
            return {"cancelled": False}
        return {"cancelled": await channel.cancel("cancelled", expected=current) is not None}
    channel.settle("cancelled")  # solo esperaba sus archivos: lo que se para es lo siguiente
    current = channel.current_turn
    if current is not None:
        return {"cancelled": await channel.cancel("cancelled", expected=current) is not None}
    return {"cancelled": await channel.cancel_head("cancelled")}


@router.post("/{conversation_id}/messages/{message_id}/speech", dependencies=[_WRITE])
async def message_speech(
    conversation_id: ConversationIdPath,
    message_id: ConversationIdPath,
    request: Request,
    principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE)),
    actor: Actor = Depends(current_actor),
) -> StreamingResponse:
    """La voz de una respuesta del agente ya terminada (5c), también del historial: el TTS se
    paga solo cuando alguien la pide. PCM16 mono a 24 kHz en streaming, como el audio de un
    turno. 404 si no es una respuesta que se pueda ver; 503 `tts_unavailable` sin TTS."""
    caller = _device(principal)  # gasta TTS: de un aparato con `conversations:write`
    conversation = await _conversation(request, actor, _WRITE_ACTION, conversation_id)
    try:
        payload = await request.app.state.openclaw.request(
            "chat.history", {"sessionKey": conversation.session_key, "limit": _HISTORY_WINDOW}
        )
    except OrchestratorRequestError as e:
        code = str(e)
        unavailable = code != ORCHESTRATOR_ERROR
        raise HTTPException(status_code=503 if unavailable else 502, detail=code) from None
    message = next(
        (m for m in history_messages(payload.get("messages")) if m["id"] == message_id), None
    )
    if message is None or message["role"] != "assistant":
        raise HTTPException(status_code=404, detail="message_not_found")
    if not message["text"]:  # solo un archivo
        raise HTTPException(status_code=422, detail="empty_message")
    return await speech_response(request, caller, message["text"])


@router.get(
    "/{conversation_id}/messages/{message_id}/attachments/{index}",
    dependencies=[_READ, Depends(_download_slot)],
)
async def message_attachment(
    conversation_id: ConversationIdPath,
    message_id: ConversationIdPath,
    index: int,
    request: Request,
    principal: Principal = Depends(require_scope(CONVERSATIONS_READ)),
    actor: Actor = Depends(current_actor),
) -> Response:
    """A file of a user message, said or still waiting, or of a reply. OpenClaw hands any file to the
    gateway's token, so the permission is this route's: only what the history of a conversation the caller
    sees names, never a source of theirs."""
    conversation = await _conversation(request, actor, _READ_ACTION, conversation_id)
    history = await _openclaw(
        request, "chat.history",
        {"sessionKey": conversation.session_key, "limit": _HISTORY_WINDOW},
    )
    found = find_stored(history, message_id, index, _going(request, conversation))
    if found is None:
        raise HTTPException(status_code=404, detail="attachment_not_found")
    file, source, oc_id = found
    if (error := file.get("error")) is not None:
        raise HTTPException(status_code=_FILE_FAILURES[error], detail=error)
    openclaw = request.app.state.openclaw
    mime = file["mime"]
    try:
        if is_reply_source(source):
            data = await openclaw.artifact(source, conversation.session_key)
            mime = served_type(file["name"], data)
        else:
            data = await openclaw.media(source, conversation.session_key, oc_id)
    except OrchestratorRequestError as e:
        raise _orchestrator_failure(e) from None
    if data is None:
        raise HTTPException(status_code=404, detail="attachment_not_found")
    shown = "inline" if mime in IMAGE_TYPES else "attachment"
    return Response(data, media_type=mime, headers={
        "Content-Disposition": f"{shown}; filename*=UTF-8''{quote(file['name'], safe='')}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private",
    })


async def speech_response(request: Request, caller: Caller, text: str) -> StreamingResponse:
    """`text` dicho con la voz del aparato, en streaming; 503 `tts_unavailable` sin TTS."""
    config = await _caller_config(caller)
    provider = request.app.state.speech.tts
    # Todo el TTS (de pago) acotado por PUSH_TTS_DRAIN_TIMEOUT_S sin progreso, como el de un aviso.
    limit = settings.PUSH_TTS_DRAIN_TIMEOUT_S
    stream = None
    try:
        stream = await asyncio.wait_for(
            provider.connect(
                provider.resolve_voice(config.tts_voice), config.tts_speed, caller.device.id
            ),
            timeout=limit,
        )
        if stream is not None:
            await asyncio.wait_for(stream.send_text_chunk(text), timeout=limit)
            await asyncio.wait_for(stream.end(), timeout=limit)
    except Exception as e:  # noqa: BLE001 — frontera: un TTS caído es 503 con código estable
        logger.warning(f"Voz bajo demanda: TTS no disponible ({describe_error(e)})")
        if stream is not None:  # conectado y caído a medias: no queda abierto
            await _close_tts(stream)
        stream = None
    if stream is None:
        raise HTTPException(status_code=503, detail="tts_unavailable")
    tts = stream
    closed = False

    async def close() -> None:
        # Idempotente y también como tarea de fondo: si el cliente se va antes de que empiece
        # el cuerpo, el `finally` del generador no corre y el TTS (de pago) quedaría abierto.
        nonlocal closed
        if not closed:
            closed = True
            await _close_tts(tts)

    async def audio():
        try:
            chunks = tts.get_audio_stream()
            while True:
                try:  # el tope, solo sobre la espera del TTS (nunca alrededor del `yield`)
                    chunk = await asyncio.wait_for(anext(chunks), timeout=limit)
                except StopAsyncIteration:
                    break
                if chunk:
                    yield chunk
        except Exception as e:  # noqa: BLE001 — frontera: el audio se corta, el cliente lo ve
            logger.warning(f"Voz bajo demanda cortada ({describe_error(e)})")
        finally:
            await close()

    return ClosingStreamingResponse(
        audio(),
        media_type="audio/L16;rate=24000;channels=1",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        background=BackgroundTask(close),
    )


async def _close_tts(stream) -> None:
    try:
        await stream.close()
    except Exception as e:  # noqa: BLE001 — limpieza: va a DEBUG
        logger.debug(f"cierre del TTS bajo demanda: {describe_error(e)}")
