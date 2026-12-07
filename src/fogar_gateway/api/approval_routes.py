"""
approval_routes.py
~~~~~~~~~~~~~~~~~~
Aprobaciones en el chat (pieza 2 de la UI del chat, `services/approvals.py`).

- `GET /conversations/{id}/approvals` (`conversations:read`): las pendientes de una conversación
  que quien llama puede ver (404 si no), con la forma de `approval_requested`. Para pintarlas al
  abrir la conversación; las nuevas llegan por `/ws/stream` y `/events`.
- `POST /approvals/{id}` (`conversations:write`), cuerpo `{"decision": "approve" | "deny"}`. En
  este orden: 422 `invalid_params` (`field`, `error`), 404 `approval_not_found` (no existe o es de
  una conversación que quien contesta no ve), 409 `already_resolved` (otra respuesta, OpenClaw o la
  caducidad ganó), 403 `missing_scope` (`authorize` con el `Actor` de quien contesta: `operate`
  para la persona de la conversación; `sensitive`, admin u owner con `home:admin`, si es de riesgo
  alto: todo comando y los plugins `critical` o sin severidad conocida; pulsar «Aprobar» es su confirmación), 503 `audit_unavailable` (una de riesgo
  alto sin poder apuntarla antes: no se contesta), 503 `orchestrator_unavailable` (no
  se pudo contestar en OpenClaw: sigue pendiente) o 200 `{"id", "decision"}`. Cada respuesta
  aplicada queda en la auditoría (`approvals.resolve*`, con su resultado).

Ni el comando ni el título van a los logs.
"""

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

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
from fogar_gateway.services.approvals import Answer, ApprovalError
from fogar_gateway.services.audit import AuditUnavailable, audit, audit_required
from fogar_gateway.services.authz import ACTIONS, Actor, Resource
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.scopes import CONVERSATIONS_READ, CONVERSATIONS_WRITE

router = APIRouter(tags=["approvals"])

_READ = ACTIONS["approvals.read"]
_RESOLVE = {"operate": ACTIONS["approvals.resolve"], "sensitive": ACTIONS["approvals.resolve.sensitive"]}
_ID_MAX = 64


def _error(status: int, code: str, **extra: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, **extra})


def _answer(raw: bytes) -> Answer:
    """`{"decision": "approve" | "deny"}`, estricto. Nunca devuelve el valor recibido."""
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


def _sees(principal: Principal, conversation: Conversation) -> bool:
    if not isinstance(principal, Caller):
        return True  # la máquina
    return conversation.visible_to(principal.device.home_id, principal.device.user_id)


def _by(principal: Principal) -> str | None:
    """Quién contestó, tal como lo ven los demás: la persona, o el aparato del hogar."""
    if isinstance(principal, PersonalCaller):
        return principal.user.display_name
    if isinstance(principal, Caller):
        return principal.device.name
    return None


@router.get("/conversations/{conversation_id}/approvals", dependencies=[gate(_READ)])
async def list_approvals(
    conversation_id: str,
    request: Request,
    actor: Actor = Depends(current_actor),
    _: Principal = Depends(require_scope(CONVERSATIONS_READ)),
) -> list[dict[str, Any]]:
    conversation = await open_conversation(
        request.app.state.conversations, actor, _READ, conversation_id
    )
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
    if approval is None or not _sees(principal, approval.conversation):
        # Una ya cerrada de una conversación que quien llama no ve también es 404.
        recent = approvals.recently_resolved(approval_id) if approval is None else None
        if recent is not None and _sees(principal, recent):
            raise _error(409, "already_resolved")
        raise _error(404, "approval_not_found")
    conversation = approval.conversation
    action = _RESOLVE[approval.level]
    decision = await enforce(actor, action, Resource(
        "conversation", conversation.id,
        home_id=conversation.home_id, owner_user_id=conversation.owner_user_id,
    ), not_found="approval_not_found")
    if approval.level == "sensitive":
        # Un acto sensible no se hace sin rastro: la fila va antes de contestar a OpenClaw.
        try:
            await audit_required(
                actor, decision, resource_type="approval", resource_id=approval.id,
                outcome="executing",
            )
        except AuditUnavailable:
            raise _error(503, "audit_unavailable") from None
    try:
        result = await approvals.resolve(approval, answer, _by(principal))
    except ApprovalError as e:
        await audit(actor, decision, resource_type="approval", resource_id=approval.id, outcome=e.code)
        raise _error(409 if e.code == "already_resolved" else 503, e.code) from None
    await audit(actor, decision, resource_type="approval", resource_id=approval.id, outcome=result)
    return {"id": approval.id, "decision": result}

