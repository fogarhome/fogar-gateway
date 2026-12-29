"""Acting on a Home Assistant entity from Fogar, without HTTP (#464, I3).

The part of `POST /home/ha/entities/{entity_id}/actions` that does not depend on FastAPI, so
that the route and the agent tools share one path: visible entity -> catalog -> policy ->
prior audit of sensitive acts -> `call_service` -> record. Every failure is a typed `Result`;
the caller maps it to its own wire format (the route to its HTTP table, a tool to its own
shape). The route keeps the order of its checks, so it calls `visible_entity` first, then parses
its body, then `act`.

From the moment the entity and the action are known, every outcome is counted and logged at
INFO without `entity_id` (it is HA content: DEBUG only; the access log masks it, see
`core/logging.HaEntityAccessFilter`). The record (no params) only keeps what reaches the
policy: a catalog 422 does not. A `Result` never carries a caller-supplied value, only a
field name and a failure kind, and never HA's text.
"""

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from fogar_gateway.services.audit import (
    AuditUnavailable,
    audit,
    audit_required,
    worth_recording,
)
from fogar_gateway.services.authz import ACTIONS, Actor
from fogar_gateway.services.authz import Decision as AuthzDecision
from fogar_gateway.services.ha import actions as catalog
from fogar_gateway.services.ha import model, store
from fogar_gateway.services.ha.client import HaError
from fogar_gateway.services.ha.home import HomeAssistantHome
from fogar_gateway.services.ha.policy import (
    ActorKind,
    DenyReason,
    action_of,
    decide_entity,
    kind_of,
)
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.stats import HaActionOutcome, gateway_stats

logger = logging.getLogger(__name__)

# Prune the action log every this many records (besides the daily prune): `store.prune`.
ACTIONS_PRUNE_EVERY_ROWS = 1_000
_recorded_since_prune = 0  # per process: a restart resets it (the startup prune already covers)

# An action or parameter name shaped like one: the only thing that goes back to the caller, to a
# log or into the record.
_ACTION_NAME = re.compile(r"[a-z_]{1,64}")
_PARAM_NAME = re.compile(r"[a-z_]{1,32}")
_HA_CODE = re.compile(r"[a-z_]{1,64}")
# `HaError.code` meaning "the tunnel is not there": no copy, closed or reopened midway, or cut by a
# resync (decision 10 of the spec).
_UNAVAILABLE_CODES = frozenset({"unavailable", "closed", "interrupted"})

Outcome = Literal[
    "ok",
    "not_found",  # no such entity, or it does not exist for this caller (not exposed to Assist)
    "unsupported_action",
    "invalid_params",  # `field` and `error`
    "denied",  # `reason`
    "confirmation_required",
    "audit_unavailable",  # a sensitive act that could not be recorded first: HA was not called
    "ha_timeout",
    "ha_unavailable",  # the copy is not ready or the tunnel is down
    "ha_action_failed",  # `ha_code` when HA's code has a safe shape
]


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    field: str | None = None  # invalid_params: the offending parameter (or `params`)
    error: str | None = None  # invalid_params: `missing`, `unknown`, `type`, `range` or `choice`
    reason: DenyReason | None = None  # denied
    ha_code: str | None = None  # ha_action_failed


@dataclass(frozen=True)
class Requester:
    """Who acts, as audit and record need it. No FastAPI types: a tool builds it as well.
    Build it with `for_actor`, so the policy's kind always comes from the audited identity."""

    who: Actor  # the full identity, for the audit
    kind: ActorKind  # what the policy sees: machine, admin or limited
    home_id: str
    actor: store.Actor  # for the action record
    client_id: str | None
    user_id: str | None

    @classmethod
    def for_actor(cls, who: Actor, home_id: str) -> "Requester":
        """The requester of `who`: the machine (`system`) or a device (a person or a household
        device; the agent with no device behind its turn is a device with no id, never the
        machine)."""
        if who.kind == "system":
            return cls(who, "machine", home_id, "machine", None, None)
        return cls(who, kind_of(who), home_id, "device", who.device_id, who.user_id)


def exposed(entity: dict) -> bool | None:
    """Only `True` is "exposed"; anything that is not a bool is "HA did not say"."""
    value = entity.get("exposed")
    return value if isinstance(value, bool) else None


async def visible_entity(
    home: HomeAssistantHome, entity_id: str, kind: ActorKind, who: Actor
) -> dict | Result:
    """The entity in the copy, or `ha_unavailable` (copy not ready) or `not_found`.

    For a `limited` caller, what is not exposed to Assist does not exist (as in `/home/ha/home`,
    the stream and `/controls`): the same `not_found`, no probing and no row in the action log.
    Admin and machine still see the policy's reasons. The `not_found` leaves a `not_exposed` deny
    in the audit (the caller does not see it)."""
    if home.status != "ready":
        return Result("ha_unavailable")
    entity = home.entity(entity_id)
    if entity is None:
        return Result("not_found")
    if kind == "limited" and exposed(entity) is not True:
        act = ACTIONS["ha.entity.act"]
        await audit(
            who, AuthzDecision("deny", "not_exposed", act.level, act.id),
            resource_type="ha_entity", resource_id=entity_id,
        )
        return Result("not_found")
    if kind != "machine" and model.is_personal(entity):  # as `/home/ha/home`: only the machine sees it
        act = ACTIONS["ha.entity.act"]
        await audit(
            who, AuthzDecision("deny", "not_visible", act.level, act.id),
            resource_type="ha_entity", resource_id=entity_id,
        )
        return Result("not_found")
    return entity


class _Order:
    """An order from the moment its entity and action are known: who, on what, and how it ends."""

    def __init__(self, req: Requester, entity_id: str, action: str) -> None:
        self.started = time.monotonic()
        self.req = req
        self.decision: AuthzDecision | None = None  # the policy's, as soon as it is known
        self.entity_id = entity_id
        self.domain = entity_id.split(".", 1)[0]
        # What the caller sends is only recorded if it is shaped like an action name.
        self.action = action if _ACTION_NAME.fullmatch(action) else "?"

    async def finish(
        self, outcome: HaActionOutcome, reason: str | None = None, *, record: bool = True
    ) -> None:
        """Counts, logs and records the outcome. Never changes the order's result.

        `record=False` for what does not reach the policy (`invalid`): it is counted and logged,
        but the record only keeps orders with a valid entity and action (so nobody fills it with
        malformed requests)."""
        ms = int((time.monotonic() - self.started) * 1000)
        gateway_stats.ha_action(outcome)
        who = self.req.client_id or "machine"
        logger.info(
            "ha: acción client_id=%s domain=%s action=%s outcome=%s ms=%d",
            who, self.domain, self.action, outcome, ms,
        )
        logger.debug(
            "ha: acción client_id=%s entity_id=%s action=%s outcome=%s reason=%s",
            who, self.entity_id, self.action, outcome, reason,
        )
        if not record:
            return
        if self.decision is not None and worth_recording(self.req.who, self.decision):
            await audit(
                self.req.who, self.decision, resource_type="ha_entity",
                resource_id=self.entity_id, outcome=outcome, duration_ms=ms,
                target=f"{self.domain}.{self.action}",
            )
        global _recorded_since_prune
        try:
            await asyncio.to_thread(
                store.record_action, self.req.home_id, self.req.actor, self.req.client_id,
                self.req.user_id, self.entity_id, self.action, outcome, reason,
            )
            _recorded_since_prune += 1
            if _recorded_since_prune >= ACTIONS_PRUNE_EVERY_ROWS:
                _recorded_since_prune = 0
                await asyncio.to_thread(store.prune, datetime.now(UTC))
        except Exception as e:  # noqa: BLE001 — boundary: a failure to record does not change what already happened to the order (HA may have run it)
            logger.error("ha: no se pudo apuntar la acción (%s)", describe_error(e))


async def _resolve(
    order: _Order, entity: dict, action: str, params: object
) -> tuple[catalog.ActionSpec, dict] | Result:
    try:
        return catalog.resolve(entity, action, params)
    except catalog.UnsupportedAction:
        await order.finish("invalid", "unsupported_action", record=False)
        return Result("unsupported_action")
    except catalog.InvalidParams as e:
        # The key is written by the caller: it only goes back if shaped like a parameter name.
        field = e.field if _PARAM_NAME.fullmatch(e.field) else "params"
        logger.debug("ha: parámetros inválidos field=%s error=%s", field, e.error)
        await order.finish("invalid", "invalid_params", record=False)
        return Result("invalid_params", field=field, error=e.error)


async def act(
    home: HomeAssistantHome,
    entity: dict,
    req: Requester,
    action: str,
    params: object,
    confirm: bool,
) -> Result:
    """One catalog action on an entity that `visible_entity` returned.

    Catalog -> policy (with the entity's override and its exposure to Assist) -> prior audit of a
    sensitive act -> HA -> record. `confirm` only counts as `True` (a `confirm` decision needs it).
    """
    entity_id = entity["entity_id"]
    order = _Order(req, entity_id, action)
    # The catalog: the action exists for this entity and its parameters are valid.
    resolved = await _resolve(order, entity, action, params)
    if isinstance(resolved, Result):
        return resolved
    # The policy. Reading the override is an `await`: afterwards the copy is looked at again, to
    # decide and send with the entity (and its exposure to Assist) of this very instant.
    overrides = await asyncio.to_thread(store.overrides, req.home_id)
    fresh = await visible_entity(home, entity_id, req.kind, req.who)
    if isinstance(fresh, Result):
        return fresh
    if fresh.get("registry_id") != entity.get("registry_id"):
        return Result("not_found")  # another entity took its id meanwhile: not the one asked for
    resolved = await _resolve(order, fresh, action, params)
    if isinstance(resolved, Result):
        return resolved
    spec, data = resolved
    decision = decide_entity(req.who, spec, fresh, exposed(fresh), overrides.get(entity_id))
    # The fine-grained reason goes to the audit; if the policy failed, a `policy_error` deny.
    order.decision = decision.fine or AuthzDecision(
        "deny", "policy_error", "sensitive", action_of("delicate").id
    )
    if decision.kind == "deny":
        reason: DenyReason = decision.reason or "policy_error"
        await order.finish("denied", reason)
        return Result("denied", reason=reason)
    if decision.kind != "allow" and not (decision.kind == "confirm" and confirm is True):
        await order.finish("confirmation_required")
        return Result("confirmation_required")
    # A sensitive act is recorded BEFORE it is sent (an `executing` row; `finish` records the
    # result in a second one): if it cannot be recorded, it is not sent (HA is not touched).
    if order.decision.level == "sensitive":
        try:
            await audit_required(
                req.who, order.decision, resource_type="ha_entity", resource_id=entity_id,
                outcome="executing", target=f"{order.domain}.{order.action}",
            )
        except AuditUnavailable:
            await order.finish("audit_unavailable")
            return Result("audit_unavailable")
    # HA. `call_service` checks the tunnel before its first `await`.
    try:
        await home.call_service(spec.domain, spec.service, data, entity_id)
    except HaError as e:
        if e.code == "timeout":
            await order.finish("ha_timeout")
            return Result("ha_timeout")
        if e.code in _UNAVAILABLE_CODES:
            await order.finish("ha_unavailable")
            return Result("ha_unavailable")
        ha_code = e.code if e.code != "error" and _HA_CODE.fullmatch(e.code) else None
        await order.finish("ha_action_failed", ha_code)
        return Result("ha_action_failed", ha_code=ha_code)
    await order.finish("ok")
    return Result("ok")
