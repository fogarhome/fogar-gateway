"""`/automations` y `/notices`: temporizadores, recordatorios, encargos al agente y sus avisos guardados.

Solo para un aparato (la máquina no tiene: 403 `device_required`): ve y toca lo del hogar y, si es
personal, lo de su persona. Lo que no puede ver es el mismo 404 que lo que no existe. Los errores
son códigos en `detail`, nunca lo que se mandó. La lógica está en `services/automations.py`.
"""

import re
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlmodel import Session

from fogar_gateway.api.conversation_routes import _caller_config, speech_response
from fogar_gateway.api.deps import (
    Caller,
    Principal,
    current_actor,
    gate,
    open_conversation,
    require_scope,
)
from fogar_gateway.core.agent_policy import AgentPolicyError, resolve_agent
from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import HomeRecord
from fogar_gateway.models.admin_schemas import ConversationIdPath
from fogar_gateway.services.authz import ACTIONS, Actor
from fogar_gateway.services.automations import (
    AutomationError,
    AutomationRow,
    Automations,
    Viewer,
    iso,
    spoken_text,
    view_automation,
    view_notice,
)
from fogar_gateway.services.scopes import CONVERSATIONS_READ, CONVERSATIONS_WRITE

router = APIRouter(tags=["automations"])

# `request_id` y un id de conversación: ASCII visible (un surrogate suelto no se puede guardar).
_ID = re.compile(r"[\x21-\x7e]{1,128}")
_STATUS = {
    "invalid_automation": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "in_the_past": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "timezone_not_set": status.HTTP_409_CONFLICT,
    "automations_limit": status.HTTP_409_CONFLICT,
    "private_only": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "orders_limit": status.HTTP_409_CONFLICT,
    "runs_limit": status.HTTP_409_CONFLICT,
    "order_running": status.HTTP_409_CONFLICT,
    "order_not_waiting": status.HTTP_409_CONFLICT,
    "automation_not_found": status.HTTP_404_NOT_FOUND,
    "notice_not_found": status.HTTP_404_NOT_FOUND,
    "notice_seen": status.HTTP_409_CONFLICT,
}


def _device(principal: Principal) -> Caller:
    if not isinstance(principal, Caller):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="device_required")
    return principal


async def _reader(principal: Principal = Depends(require_scope(CONVERSATIONS_READ))) -> Caller:
    return _device(principal)


async def _writer(principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE))) -> Caller:
    return _device(principal)


def _service(request: Request) -> Automations:
    return request.app.state.automations


def _error(code: str) -> HTTPException:
    return HTTPException(status_code=_STATUS[code], detail=code)


def _not_found(what: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{what}_not_found")


async def _body(request: Request) -> dict[str, Any]:
    """El cuerpo, leído a mano: cualquier fallo es `invalid_automation`."""
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise _error("invalid_automation")
    return body


async def _order(request: Request) -> tuple[dict[str, Any], str]:
    """El cuerpo y su `request_id`."""
    body = await _body(request)
    request_id = body.pop("request_id", None)
    if not isinstance(request_id, str) or not _ID.fullmatch(request_id):
        raise _error("invalid_automation")
    return body, request_id


def _timezone(caller: Caller = Depends(_reader)) -> str | None:
    with Session(get_engine()) as session:
        home = session.get(HomeRecord, caller.device.home_id)
        return home.timezone if home is not None else None


@router.get("/automations", dependencies=[gate("automations.read")])
async def list_automations(
    request: Request, caller: Caller = Depends(_reader), timezone: str | None = Depends(_timezone)
) -> dict[str, Any]:
    rows = await _service(request).list_active(Viewer.of(caller.device))
    return {
        "now": iso(datetime.now(UTC)),
        "timezone": timezone,
        "automations": [view_automation(row, caller.device.id) for row in rows],
    }


@router.post(
    "/automations", status_code=status.HTTP_201_CREATED, dependencies=[gate("automations.write")]
)
async def create_automation(
    request: Request,
    response: Response,
    caller: Caller = Depends(_writer),
    actor: Actor = Depends(current_actor),
) -> dict[str, Any]:
    body, request_id = await _order(request)
    chosen = body.pop("conversation", None)
    device = caller.device
    owner, agent = device.user_id, None
    if chosen is not None:
        if not isinstance(chosen, str) or not _ID.fullmatch(chosen):
            raise _error("invalid_automation")
        conversation = await open_conversation(
            request.app.state.conversations, actor, ACTIONS["automations.write"], chosen
        )
        owner, agent = conversation.owner_user_id, conversation.agent
    elif body.get("kind") == "order":  # sin conversación, el agente que se diga o el de siempre
        wanted = body.pop("agent", None)
        if wanted is not None and not isinstance(wanted, str):
            raise _error("invalid_automation")
        try:
            agent = resolve_agent(
                wanted, await _caller_config(caller), request.app.state.openclaw.gateway_info
            )
        except AgentPolicyError as e:
            raise HTTPException(status_code=422, detail=f"agent_{e.kind}") from None
    try:
        row, created = await _service(request).create(
            body, home_id=device.home_id, owner_user_id=owner, created_by_user_id=device.user_id,
            client_id=device.id, conversation_id=chosen,
            request_key=f"http:{device.id}:{request_id}", agent=agent,
        )
    except AutomationError as e:
        raise _error(e.code) from None
    if not created:
        response.status_code = status.HTTP_200_OK
    return view_automation(row, device.id)


async def _edited(caller: Caller, change: Awaitable[AutomationRow]) -> dict[str, Any]:
    try:
        return view_automation(await change, caller.device.id)
    except AutomationError as e:
        raise _error(e.code) from None


@router.patch("/automations/{automation_id}", dependencies=[gate("automations.write")])
async def change_automation(
    automation_id: ConversationIdPath, request: Request, caller: Caller = Depends(_writer)
) -> dict[str, Any]:
    body, device = await _body(request), caller.device
    return await _edited(caller, _service(request).change_order(
        Viewer.of(device), automation_id, body, device.id
    ))


@router.post("/automations/{automation_id}/run", dependencies=[gate("automations.write")])
async def run_automation(
    automation_id: ConversationIdPath, request: Request, caller: Caller = Depends(_writer)
) -> dict[str, Any]:
    device = caller.device
    return await _edited(
        caller, request.app.state.orders.run_now(Viewer.of(device), automation_id, device.id)
    )


@router.post("/automations/{automation_id}/continue", dependencies=[gate("automations.write")])
async def continue_automation(
    automation_id: ConversationIdPath, request: Request, caller: Caller = Depends(_writer)
) -> dict[str, Any]:
    device = caller.device
    return await _edited(
        caller, request.app.state.orders.resume(Viewer.of(device), automation_id, device.id)
    )


@router.delete(
    "/automations/{automation_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[gate("automations.write")],
)
async def cancel_automation(
    automation_id: ConversationIdPath, request: Request, caller: Caller = Depends(_writer)
) -> None:
    if not await _service(request).cancel(Viewer.of(caller.device), automation_id):
        raise _not_found("automation")


@router.get("/notices", dependencies=[gate("notices.read")])
async def list_notices(request: Request, caller: Caller = Depends(_reader)) -> dict[str, Any]:
    rows = await _service(request).unseen(Viewer.of(caller.device))
    return {
        "now": iso(datetime.now(UTC)),
        "notices": [view_notice(row, caller.device.id) for row in rows],
    }


@router.post(
    "/notices/{notice_id}/seen", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[gate("notices.write")],
)
async def notice_seen(
    notice_id: ConversationIdPath, request: Request, caller: Caller = Depends(_writer)
) -> None:
    device = caller.device
    if not await _service(request).mark_seen(
        Viewer.of(device), notice_id, user_id=device.user_id, client_id=device.id
    ):
        raise _not_found("notice")


@router.post(
    "/notices/{notice_id}/snooze", status_code=status.HTTP_201_CREATED,
    dependencies=[gate("automations.write")],
)
async def snooze_notice(
    notice_id: ConversationIdPath, request: Request, response: Response,
    caller: Caller = Depends(_writer),
) -> dict[str, Any]:
    body, request_id = await _order(request)
    if set(body) != {"in_s"}:
        raise _error("invalid_automation")
    device = caller.device
    try:
        row, created = await _service(request).snooze(
            Viewer.of(device), notice_id, body["in_s"], user_id=device.user_id, client_id=device.id,
            request_key=f"snooze:{device.id}:{notice_id}:{request_id}",
        )
    except AutomationError as e:
        raise _error(e.code) from None
    if not created:
        response.status_code = status.HTTP_200_OK
    return view_automation(row, device.id)


@router.post("/notices/{notice_id}/speech", dependencies=[gate("notices.write")])
async def notice_speech(
    notice_id: ConversationIdPath, request: Request, caller: Caller = Depends(_writer)
) -> StreamingResponse:
    row = await _service(request).notice(Viewer.of(caller.device), notice_id)
    if row is None:
        raise _not_found("notice")
    return await speech_response(request, caller, spoken_text(row))
