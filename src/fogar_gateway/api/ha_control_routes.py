"""
ha_control_routes.py
~~~~~~~~~~~~~~~~~~~~
Control `/home/ha` (#464, I3): act on the Home Assistant house from Fogar.

- `POST /home/ha/entities/{entity_id}/actions` (`home:control`): one action of the catalog
  (`services/ha/actions.py`) on an entity of the copy, if the policy
  (`services/ha/policy.py`) allows it. The work itself is `services/ha/control.py`; this route
  parses the request and maps each `control.Result` to the table below, in this order:
  404 `entity_not_found` (also an `entity_id` of odd shape, without touching the DB or HA, and
  for a non-admin an entity not exposed to Assist: it does not exist for them),
  503 `ha_unavailable`, 422 `unsupported_action` / `invalid_params`, 403 `action_not_allowed`
  (+ `reason`), 409 `confirmation_required`, 503 `audit_unavailable` (a sensitive act that could
  not be recorded first: it is not sent to HA), 504 `ha_timeout`, 502 `ha_action_failed`
  (+ `ha_code`), 200 `{"ok": true}`.
- `GET /home/ha/controls` (`home:read` or `home:control`): for the caller, the actions of
  each entity with their decision. It is what the panel draws.
- `GET|PUT|DELETE /home/ha/policies[/{entity_id}]` (`home:admin`): the per-entity setting.
- `GET /home/ha/actions` (`home:admin`): the record, most recent first.

No value ever leaves the body: only the field and the kind of failure. HA's text never leaves.
"""

import asyncio
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any, cast, get_args

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fogar_gateway.api.deps import (
    MISSING_SCOPE,
    Caller,
    Principal,
    current_actor,
    current_principal,
    declares,
    gate,
    require_any_scope,
    require_scope,
)
from fogar_gateway.api.home_routes import deny
from fogar_gateway.db.models import DEFAULT_HOME_ID
from fogar_gateway.services.audit import add_audit
from fogar_gateway.services.authz import ACTIONS, Actor
from fogar_gateway.services.authz import Decision as AuthzDecision
from fogar_gateway.services.authz.permissions import held
from fogar_gateway.services.ha import actions as catalog
from fogar_gateway.services.ha import control, model, store
from fogar_gateway.services.ha.home import HomeAssistantHome
from fogar_gateway.services.ha.policy import (
    Decision,
    Mode,
    can_be_everyday,
    decide_entity,
    in_force,
    kind_of,
)
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import HOME_CONTROL, HOME_READ

logger = logging.getLogger(__name__)

# How often the record is pruned (besides at startup): `store.prune`. The prune every N rows is
# `control.ACTIONS_PRUNE_EVERY_ROWS`.
ACTIONS_PRUNE_EVERY_S = 86_400

ACTIONS_LIMIT_DEFAULT = 50
ACTIONS_LIMIT_MAX = 200

_ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
_POSITIVE_INT = re.compile(r"[0-9]{1,18}")
_MODES: frozenset[str] = frozenset(get_args(Mode))

router = APIRouter(prefix="/home/ha", tags=["home-assistant"])


class ActionRequest(BaseModel):
    """An order's body. Strict: no conversions (`"confirm": 1`) and no extra keys."""

    model_config = ConfigDict(extra="forbid", strict=True)

    action: str
    params: dict[str, Any] | None = None
    confirm: bool = False


class PolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    mode: str = Field(max_length=32)


def _error(status_code: int, code: str, **extra: object) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, **extra})


def _home_id(principal: Principal) -> str:
    """The caller's home. The HA copy is one per gateway and the policy and the record belong to
    the single home (`DEFAULT_HOME_ID`): a device of another home does not act on it."""
    home_id = principal.device.home_id if isinstance(principal, Caller) else DEFAULT_HOME_ID
    if home_id != DEFAULT_HOME_ID:
        raise _error(403, "ha_other_home")
    return home_id


def _unavailable(home: HomeAssistantHome) -> HTTPException:
    return _error(503, "ha_unavailable", status=home.status)


def _invalid(field: str, error: str) -> HTTPException:
    return _error(422, "invalid_params", field=field, error=error)


def _failure(result: control.Result, home: HomeAssistantHome) -> HTTPException:
    """The HTTP response for a `control.Result` that is not `ok`."""
    match result.outcome:
        case "not_found":
            return _error(404, "entity_not_found")
        case "ha_unavailable":
            return _unavailable(home)
        case "unsupported_action":
            return _error(422, "unsupported_action")
        case "invalid_params":
            return _invalid(result.field or "params", result.error or "type")
        case "denied":
            return _error(403, "action_not_allowed", reason=result.reason)
        case "confirmation_required":
            return _error(409, "confirmation_required")
        case "audit_unavailable":
            return _error(503, "audit_unavailable")
        case "ha_timeout":
            return _error(504, "ha_timeout")
        case _:  # ha_action_failed (`ok` never gets here)
            return _error(
                502, "ha_action_failed", **({"ha_code": result.ha_code} if result.ha_code else {})
            )


def _parse[M: BaseModel](model: type[M], raw: bytes) -> M:
    """The body, or 422 `invalid_params` with the field and the kind of failure; never the value."""
    try:
        return model.model_validate(json.loads(raw))
    except ValidationError as e:
        first = e.errors(include_input=False, include_url=False, include_context=False)[0]
        loc, kind = first["loc"], first["type"]
        field = loc[0] if loc and loc[0] in model.model_fields else "body"
        error = {"missing": "missing", "extra_forbidden": "unknown"}.get(kind, "type")
        logger.debug("ha: cuerpo inválido field=%s error=%s", field, kind)
        raise _invalid(str(field), error) from None
    except (ValueError, RecursionError):  # not JSON (or not UTF-8, or nests endlessly)
        logger.debug("ha: cuerpo inválido field=body error=json")
        raise _invalid("body", "type") from None


def _entity(home: HomeAssistantHome, entity_id: str) -> dict:
    """The entity in the copy, or 503 (copy not ready) or 404 (not there)."""
    if home.status != "ready":
        raise _unavailable(home)
    entity = home.entity(entity_id)
    if entity is None:
        raise _error(404, "entity_not_found")
    return entity


# `:path` in the routes with `entity_id`: an id with slashes (`light.x/../y`) gets here and is the
# same 404 `entity_not_found`, instead of falling into another route.
# HA's policy is `authorize`'s view of these two actions (`safe_decide`): the route declares them
# and `control.act` decides (a `confirm`, an exposure, a per-entity setting).
@router.post(
    "/entities/{entity_id:path}/actions",
    dependencies=[
        Depends(declares(ACTIONS["ha.entity.act"], ACTIONS["ha.entity.act.delicate"]))
    ],
)
async def post_action(
    entity_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(HOME_CONTROL)),
    who: Actor = Depends(current_actor),
) -> dict:
    # 1. An id of odd shape reaches neither the copy, nor the DB, nor HA.
    if not _ENTITY_ID.fullmatch(entity_id):
        raise _error(404, "entity_not_found")
    home: HomeAssistantHome = request.app.state.ha_home
    # The body is read now (the only `await` until the entity is looked up) but looked at after
    # the copy and the entity: the order of the responses is the table's.
    raw = await request.body()
    # 2 and 3. The ready copy and the entity in it (for a `limited`, only if exposed).
    # The same kind `Requester.for_actor` gives below: it comes from the audited identity.
    entity = await control.visible_entity(home, entity_id, kind_of(who), who)
    if isinstance(entity, control.Result):
        raise _failure(entity, home)
    body = _parse(ActionRequest, raw)
    req = control.Requester.for_actor(who, _home_id(principal))
    # 4 to 6. Catalog, policy, prior audit, HA and record (`control.act`).
    result = await control.act(home, entity, req, body.action, body.params, body.confirm)
    if result.outcome != "ok":
        raise _failure(result, home)
    return {"ok": True}


@router.get("/controls", dependencies=[gate("ha.home.read")])
async def get_controls(
    request: Request,
    principal: Principal = Depends(require_any_scope(HOME_READ, HOME_CONTROL)),
    who: Actor = Depends(current_actor),
) -> dict:
    home: HomeAssistantHome = request.app.state.ha_home
    if home.status != "ready":
        raise _unavailable(home)
    overrides = await asyncio.to_thread(store.overrides, _home_id(principal))
    if home.status != "ready":  # it changed while the DB was being read
        raise _unavailable(home)
    kind = kind_of(who)
    # Whoever sees the house without `home:control` cannot act: the same the `POST` would say,
    # without evaluating the policy: every row comes out `deny missing_scope` in the response (a
    # 200, not an access denied: it leaves no audit row).
    can_act = not isinstance(principal, Caller) or HOME_CONTROL in principal.device.scopes
    out: dict[str, list[dict]] = {}
    for entity in home.entities():
        entity_id = entity.get("entity_id")
        specs = catalog.available(entity)
        if not isinstance(entity_id, str) or not specs:
            continue
        override = overrides.get(entity_id)
        exposed = control.exposed(entity)
        if kind == "limited" and exposed is not True:
            continue  # as `/home/ha/home` and the stream: what is not exposed does not exist for them
        if kind != "machine" and model.is_personal(entity):
            continue  # nor what is personal (`model.is_personal`), for anyone but the machine
        rows = []
        for spec in specs:
            level = catalog.level_of(spec, entity)
            decision = (
                decide_entity(who, spec, entity, exposed, override)
                if can_act else Decision("deny", MISSING_SCOPE)
            )
            rows.append({
                "action": spec.action, "level": level,
                "decision": decision.kind, "reason": decision.reason,
            })
        out[entity_id] = rows
    return {"entities": out}


@router.get("/policies", dependencies=[gate("ha.policies.read")])
async def get_policies(
    request: Request,
    principal: Principal = Depends(current_principal),
    actor: Actor = Depends(current_actor),
) -> dict:
    home_id = _home_id(principal)
    rows = await asyncio.to_thread(store.list_overrides, home_id)
    settings = await asyncio.to_thread(store.overrides, home_id)
    # Of the copy of now (without one, nothing): what asks only because Fogar does not know what it
    # does. A hidden entity still asks, but it is not offered for classification: the panel hides it.
    home: HomeAssistantHome = request.app.state.ha_home
    # Only for whoever may classify them: with the settings alone, a person does not see the house.
    entities = home.entities() if "house.open" in held(actor) else []
    personal_too = kind_of(actor) == "machine"  # what is personal, only the machine (`/home/ha/home`)
    unknown = [
        e for e in entities
        if e["hidden"] is not True and can_be_everyday(e) and (personal_too or not model.is_personal(e))
    ]
    hidden = set() if personal_too else {e["entity_id"] for e in home.entities() if model.is_personal(e)}
    # `mode` is what is stored as is; `known: false` = a value outside the contract (the policy
    # treats it as `blocked`), so the panel flags it.
    return {
        "policies": [
            {**row, "known": row["mode"] in _MODES} for row in rows if row["entity_id"] not in hidden
        ],
        "classifiable": sorted(e["entity_id"] for e in unknown if e["registry_id"]),
        "unclassified": sorted(
            e["entity_id"] for e in unknown
            if in_force(e, settings.get(e["entity_id"])) is None
        ),
    }


async def _may_open_doors(actor: Actor, decision: AuthzDecision, entity_id: str) -> None:
    """What is delicate or blocked is decided by someone who may do it: otherwise `settings` alone would
    lift the limits the house puts on them."""
    if "house.open" not in held(actor):
        raise await asyncio.to_thread(
            deny, actor, decision, "permissions_not_yours", "ha_entity", entity_id
        )


@router.put("/policies/{entity_id:path}")
async def put_policy(
    entity_id: str,
    request: Request,
    principal: Principal = Depends(current_principal),
    actor: Actor = Depends(current_actor),
    decision: AuthzDecision = gate("ha.policies.set"),
) -> dict:
    await _may_open_doors(actor, decision, entity_id)
    if not _ENTITY_ID.fullmatch(entity_id):
        raise _error(404, "entity_not_found")
    raw = await request.body()
    # Only an entity that is in the copy gets a setting (without a copy it is not known whether it exists).
    entity = _entity(request.app.state.ha_home, entity_id)
    if kind_of(actor) != "machine" and model.is_personal(entity):
        raise _error(404, "entity_not_found")  # as `/home/ha/home`: it does not exist for them
    body = _parse(PolicyRequest, raw)
    if body.mode not in _MODES:
        raise _invalid("mode", "choice")
    registry_id = None
    if body.mode == "everyday":
        if not can_be_everyday(entity):
            raise _error(422, "not_classifiable")
        # From the gateway's own copy, never from the caller: what is marked is this very entity.
        registry_id = entity["registry_id"]
        if registry_id is None:
            raise _error(422, "no_registry_id")
    by = principal.device.id if isinstance(principal, Caller) else None
    by_kind: store.Actor = "device" if by else "machine"
    await asyncio.to_thread(
        store.set_override, _home_id(principal), entity_id, cast(Mode, body.mode), by_kind, by,
        lambda s: add_audit(  # `manage`: the row goes in the setting's transaction
            s, actor, decision, resource_type="ha_entity", resource_id=entity_id, target=body.mode
        ),
        registry_id=registry_id,
    )
    logger.info("ha: ajuste de entidad puesto client_id=%s mode=%s", by or "machine", body.mode)
    request.app.state.ha_home.controls_changed()
    return {"ok": True}


@router.delete("/policies/{entity_id:path}")
async def delete_policy(
    entity_id: str,
    request: Request,
    principal: Principal = Depends(current_principal),
    actor: Actor = Depends(current_actor),
    decision: AuthzDecision = gate("ha.policies.delete"),
) -> dict:
    await _may_open_doors(actor, decision, entity_id)
    # It does not look at the copy: the row of an entity that is no longer in HA can be deleted.
    if not _ENTITY_ID.fullmatch(entity_id) or not await asyncio.to_thread(
        store.delete_override, _home_id(principal), entity_id,
        lambda s: add_audit(s, actor, decision, resource_type="ha_entity", resource_id=entity_id),
    ):
        raise _error(404, "entity_not_found")
    by = principal.device.id if isinstance(principal, Caller) else None
    logger.info("ha: ajuste de entidad quitado client_id=%s", by or "machine")
    request.app.state.ha_home.controls_changed()
    return {"ok": True}


def _positive_int(field: str, value: str) -> int:
    if not _POSITIVE_INT.fullmatch(value) or int(value) < 1:
        raise _invalid(field, "type")
    return int(value)


@router.get("/actions", dependencies=[gate("ha.actions.read")])
async def get_actions(
    before: str | None = None,
    limit: str | None = None,
    principal: Principal = Depends(current_principal),
) -> dict:
    # `before`: an `id` (positive integer) or nothing. `limit`: clamped to 1..200.
    before_id = None if before is None else _positive_int("before", before)
    size = ACTIONS_LIMIT_DEFAULT
    if limit is not None:
        try:
            size = int(limit)
        except ValueError:
            raise _invalid("limit", "type") from None
        size = max(1, min(size, ACTIONS_LIMIT_MAX))
    rows = await asyncio.to_thread(store.list_actions, _home_id(principal), before_id, size)
    return {"actions": rows}


async def prune_actions_loop() -> None:
    """Pruning the record: one at startup and another every `ACTIONS_PRUNE_EVERY_S`. The lifespan
    starts it and its `Teardown` cancels it."""
    while True:
        try:
            removed = await asyncio.to_thread(store.prune, datetime.now(UTC))
        except Exception as e:  # noqa: BLE001 — boundary: background task; a failed prune does not stop the gateway and is retried on the next one
            logger.warning("ha: la poda del registro de acciones falló (%s)", describe_error(e))
        else:
            if removed:
                logger.info("ha: registro de acciones podado n=%d", removed)
        await asyncio.sleep(ACTIONS_PRUNE_EVERY_S)
