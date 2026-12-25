"""
approval_routes.py
~~~~~~~~~~~~~~~~~~
Approvals in the chat (chat UI piece 2, `services/approvals.py`).

- `GET /approvals` (`conversations:read`): every pending one the caller can see, at most
  `MAX_PENDING` (64), the one that expires first on top, shaped like `approval_requested`: the same filter as
  `/events` (`visible_to` and the device's `allowed_agents`). For an inbox across conversations,
  on start or after a `resync`.
- `GET /conversations/{id}/approvals` (`conversations:read`): the pending ones of a conversation
  the caller can see (404 if not), shaped like `approval_requested`. To render them when opening
  the conversation; new ones arrive via `/ws/stream` and `/events`.
- `POST /approvals/{id}` (`conversations:write`), body `{"decision": "approve" | "deny"}`. In
  this order: 422 `invalid_params` (`field`, `error`), 401 `not_authenticated` (a device retired
  meanwhile: its policy is read again for `allowed_agents`), 404 `approval_not_found` (it does not
  exist or belongs to a conversation the caller cannot see or to an agent outside the device's
  `allowed_agents`), 409 `already_resolved` (another
  answer, OpenClaw or the expiry won), 403 `missing_scope` (`authorize` with the answering
  `Actor`: `operate` for the person in the conversation; `sensitive`, admin or owner with
  `home:admin`, if high risk: every command and plugins that are `critical` or of unknown
  severity; clicking "Approve" is their confirmation), 503 `audit_unavailable` (a high-risk one
  that cannot be recorded first: it is not answered), 503 `orchestrator_unavailable` (could not
  answer in OpenClaw: still pending) or 200 `{"id", "decision"}`. Each applied answer is recorded
  in the audit log (`approvals.resolve*`, with its outcome).

Neither the command nor the title go to the logs.
"""

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from fogar_gateway.api.conversation_routes import _caller_config
from fogar_gateway.api.deps import (
    Caller,
    PersonalCaller,
    Principal,
    current_actor,
    declares,
    enforce,
    gate,
    open_conversation,
    require_scope,
)
from fogar_gateway.models.schemas import ClientConfig
from fogar_gateway.services.approvals import Answer, ApprovalError
from fogar_gateway.services.audit import AuditUnavailable, audit, audit_required
from fogar_gateway.services.authz import ACTIONS, Actor, Resource
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.events import agent_allowed
from fogar_gateway.services.scopes import CONVERSATIONS_READ, CONVERSATIONS_WRITE

router = APIRouter(tags=["approvals"])

_READ = ACTIONS["approvals.read"]
_RESOLVE = {"operate": ACTIONS["approvals.resolve"], "sensitive": ACTIONS["approvals.resolve.sensitive"]}
_ID_MAX = 64


def _error(status: int, code: str, **extra: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, **extra})


def _answer(raw: bytes) -> Answer:
    """`{"decision": "approve" | "deny"}`, strict. Never returns the received value."""
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise _error(422, "invalid_params", field="body", error="type") from None
    if not isinstance(body, dict):
        raise _error(422, "invalid_params", field="body", error="type")
    if set(body) - {"decision"}:
        raise _error(422, "invalid_params", field="body", error="unknown")
    decision = body.get("decision")
    if decision is None:
        raise _error(422, "invalid_params", field="decision", error="missing")
    if decision not in ("approve", "deny"):
        raise _error(422, "invalid_params", field="decision", error="choice")
    return decision  # type: ignore[no-any-return]


async def _config(principal: Principal) -> ClientConfig | None:
    """The device's current policy (None for the machine: it has none)."""
    return await _caller_config(principal) if isinstance(principal, Caller) else None


def _sees(principal: Principal, conversation: Conversation, config: ClientConfig | None) -> bool:
    """Like what reaches the device via `/events`: its conversation and an agent it may use."""
    if not isinstance(principal, Caller):
        return True  # the machine
    return conversation.visible_to(principal.device.home_id, principal.device.user_id) and (
        config is None or agent_allowed(config, conversation.session_key)
    )


def _by(principal: Principal) -> str | None:
    """Who answered, as the others see it: the person, or the household device."""
    if isinstance(principal, PersonalCaller):
        return principal.user.display_name
    if isinstance(principal, Caller):
        return principal.device.name
    return None


@router.get("/approvals", dependencies=[gate(_READ)])
async def list_all_approvals(
    request: Request, principal: Principal = Depends(require_scope(CONVERSATIONS_READ)),
) -> list[dict[str, Any]]:
    # Like `DeviceEvents.attach`: what reaches this device live via `/events`, nothing more.
    config = await _config(principal)
    return [
        a.requested() for a in request.app.state.approvals.pending()
        if _sees(principal, a.conversation, config)
    ]


@router.get("/conversations/{conversation_id}/approvals", dependencies=[gate(_READ)])
async def list_approvals(
    conversation_id: str,
    request: Request,
    actor: Actor = Depends(current_actor),
    principal: Principal = Depends(require_scope(CONVERSATIONS_READ)),
) -> list[dict[str, Any]]:
    conversation = await open_conversation(
        request.app.state.conversations, actor, _READ, conversation_id
    )
    if not _sees(principal, conversation, await _config(principal)):
        return []  # suya, de un agente que ya no puede usar: la lee, no contesta por él
    return [a.requested() for a in request.app.state.approvals.pending_for(conversation.id)]


@router.post(
    "/approvals/{approval_id}", dependencies=[Depends(declares(*_RESOLVE.values()))]
)
async def resolve_approval(
    approval_id: str,
    request: Request,
    actor: Actor = Depends(current_actor),
    principal: Principal = Depends(require_scope(CONVERSATIONS_WRITE)),
) -> dict[str, str]:
    answer = _answer(await request.body())
    approvals = request.app.state.approvals
    approval = approvals.get(approval_id) if len(approval_id) <= _ID_MAX else None
    config = await _config(principal)
    if approval is None or not _sees(principal, approval.conversation, config):
        # One already closed from a conversation the caller cannot see is also a 404.
        recent = approvals.recently_resolved(approval_id) if approval is None else None
        if recent is not None and _sees(principal, recent, config):
            raise _error(409, "already_resolved")
        raise _error(404, "approval_not_found")
    conversation = approval.conversation
    action = _RESOLVE[approval.level]
    decision = await enforce(actor, action, Resource(
        "conversation", conversation.id,
        home_id=conversation.home_id, owner_user_id=conversation.owner_user_id,
        agent=conversation.agent.lower(),
    ), not_found="approval_not_found")
    if approval.level == "sensitive":
        # A sensitive act is never done without a trace: the row goes in before answering OpenClaw.
        try:
            await audit_required(
                actor, decision, resource_type="approval", resource_id=approval.id,
                outcome="executing",
            )
        except AuditUnavailable:
            raise _error(503, "audit_unavailable") from None
    try:
        result = await approvals.resolve(approval, answer, _by(principal), actor)
    except ApprovalError as e:
        await audit(actor, decision, resource_type="approval", resource_id=approval.id, outcome=e.code)
        raise _error(409 if e.code == "already_resolved" else 503, e.code) from None
    await audit(actor, decision, resource_type="approval", resource_id=approval.id, outcome=result)
    return {"id": approval.id, "decision": result}

