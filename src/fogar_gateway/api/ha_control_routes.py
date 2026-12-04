"""
ha_control_routes.py
~~~~~~~~~~~~~~~~~~~~
`/home/ha` de control (#464, I3): actuar sobre la casa de Home Assistant desde Fogar.

- `POST /home/ha/entities/{entity_id}/actions` (`home:control`): una acción del catálogo
  (`services/ha/actions.py`) sobre una entidad de la copia, si la política
  (`services/ha/policy.py`) la deja. Las respuestas son la tabla de la spec, en este orden:
  404 `entity_not_found` (también un `entity_id` con forma rara, sin tocar la BD ni HA, y para
  quien no es admin una entidad no expuesta a Assist: no existe para él),
  503 `ha_unavailable`, 422 `unsupported_action` / `invalid_params`, 403 `action_not_allowed`
  (+ `reason`), 409 `confirmation_required`, 503 `audit_unavailable` (un acto sensible que no se
  pudo apuntar antes: no se manda a HA), 504 `ha_timeout`, 502 `ha_action_failed`
  (+ `ha_code`), 200 `{"ok": true}`.
- `GET /home/ha/controls` (`home:read` o `home:control`): para quien llama, las acciones de
  cada entidad con su decisión. Es lo que pinta el panel.
- `GET|PUT|DELETE /home/ha/policies[/{entity_id}]` (`home:admin`): el ajuste por entidad.
- `GET /home/ha/actions` (`home:admin`): el registro, lo más reciente primero.

Desde que la entidad y la acción se conocen, cada salida se cuenta y va al log a INFO sin
`entity_id` (es contenido de HA: solo a DEBUG; el log de acceso lo enmascara,
`core/logging.HaEntityAccessFilter`). El registro (sin parámetros) guarda solo lo que llega a
la política: un 422 del catálogo no.
Del cuerpo nunca sale un valor: solo el campo y el tipo de fallo. De HA nunca sale su texto.
"""

import asyncio
import json
import logging
import re
import time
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
    decides,
    require,
    require_any_scope,
    require_scope,
)
from fogar_gateway.db.models import DEFAULT_HOME_ID
from fogar_gateway.services.audit import (
    AuditUnavailable,
    add_audit,
    audit,
    audit_required,
    worth_recording,
)
from fogar_gateway.services.authz import ACTIONS, Actor
from fogar_gateway.services.authz import Decision as AuthzDecision
from fogar_gateway.services.ha import actions as catalog
from fogar_gateway.services.ha import store
from fogar_gateway.services.ha.client import HaError
from fogar_gateway.services.ha.home import HomeAssistantHome
from fogar_gateway.services.ha.policy import (
    Decision,
    DenyReason,
    Override,
    action_of,
    actor_kind,
    safe_decide,
)
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import HOME_CONTROL, HOME_READ
from fogar_gateway.services.stats import HaActionOutcome, gateway_stats

logger = logging.getLogger(__name__)

# Cada cuánto se poda el registro (además de al arrancar): `store.prune`.
ACTIONS_PRUNE_EVERY_S = 86_400
# ...y cada tantos apuntes, para que un ráfaga no deje crecer el registro hasta la poda diaria.
ACTIONS_PRUNE_EVERY_ROWS = 1_000
_recorded_since_prune = 0  # en proceso: un reinicio lo pone a 0 (la poda de arranque ya cubre)

ACTIONS_LIMIT_DEFAULT = 50
ACTIONS_LIMIT_MAX = 200

_ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
# Un nombre de acción o de parámetro con forma de serlo: lo único que vuelve a quien llama,
# va a un log o se guarda en el registro.
_ACTION_NAME = re.compile(r"[a-z_]{1,64}")
_PARAM_NAME = re.compile(r"[a-z_]{1,32}")
_HA_CODE = re.compile(r"[a-z_]{1,64}")
_POSITIVE_INT = re.compile(r"[0-9]{1,18}")
_MODES: frozenset[str] = frozenset(get_args(Override))
# `HaError.code` que significan «el túnel no está»: sin copia, cerrado o reabierto a mitad, o
# cortado por una resincronización (decisión 10 de la spec).
_UNAVAILABLE_CODES = frozenset({"unavailable", "closed", "interrupted"})

router = APIRouter(prefix="/home/ha", tags=["home-assistant"])


class ActionRequest(BaseModel):
    """El cuerpo de una orden. Estricto: ni conversiones (`"confirm": 1`) ni claves de más."""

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
    """El hogar de quien llama. La copia de HA es una por gateway y la política y el registro
    son del hogar único (`DEFAULT_HOME_ID`): un aparato de otro hogar no actúa sobre ella."""
    home_id = principal.device.home_id if isinstance(principal, Caller) else DEFAULT_HOME_ID
    if home_id != DEFAULT_HOME_ID:
        raise _error(403, "ha_other_home")
    return home_id


def _unavailable(home: HomeAssistantHome) -> HTTPException:
    return _error(503, "ha_unavailable", status=home.status)


def _invalid(field: str, error: str) -> HTTPException:
    return _error(422, "invalid_params", field=field, error=error)


def _parse[M: BaseModel](model: type[M], raw: bytes) -> M:
    """El cuerpo, o 422 `invalid_params` con el campo y el tipo de fallo; nunca el valor."""
    try:
        return model.model_validate(json.loads(raw))
    except ValidationError as e:
        first = e.errors(include_input=False, include_url=False, include_context=False)[0]
        loc, kind = first["loc"], first["type"]
        field = loc[0] if loc and loc[0] in model.model_fields else "body"
        error = {"missing": "missing", "extra_forbidden": "unknown"}.get(kind, "type")
        logger.debug("ha: cuerpo inválido field=%s error=%s", field, kind)
        raise _invalid(str(field), error) from None
    except (ValueError, RecursionError):  # no es JSON (o no es UTF-8, o anida sin fin)
        logger.debug("ha: cuerpo inválido field=body error=json")
        raise _invalid("body", "type") from None


def _entity(home: HomeAssistantHome, entity_id: str) -> dict:
    """La entidad de la copia, o 503 (copia no lista) o 404 (no está)."""
    if home.status != "ready":
        raise _unavailable(home)
    entity = home.entity(entity_id)
    if entity is None:
        raise _error(404, "entity_not_found")
    return entity


def _exposed(entity: dict) -> bool | None:
    """Solo `True` es «expuesta»; lo que no sea un bool es «HA no lo dijo»."""
    value = entity.get("exposed")
    return value if isinstance(value, bool) else None


async def _visible_entity(
    home: HomeAssistantHome, entity_id: str, principal: Principal, who: Actor
) -> dict:
    """`_entity`, y para un `limited` lo no expuesto a Assist no existe (como en `/home/ha/home`,
    el stream y `/controls`): el mismo 404, sin sondear con 422 vs 404 ni dejar fila en el registro
    de acciones. El admin y la máquina siguen viendo los motivos de la política. El 404 deja un deny
    `not_exposed` en la auditoría (quien llama no lo ve)."""
    entity = _entity(home, entity_id)
    if actor_kind(principal) == "limited" and _exposed(entity) is not True:
        act = ACTIONS["ha.entity.act"]
        await audit(
            who, AuthzDecision("deny", "not_exposed", act.level, act.id),
            resource_type="ha_entity", resource_id=entity_id,
        )
        raise _error(404, "entity_not_found")
    return entity


class _Order:
    """Una orden desde que se conocen su entidad y su acción: quién, sobre qué, y cómo acaba."""

    def __init__(self, principal: Principal, who: Actor, entity_id: str, action: str) -> None:
        self.started = time.monotonic()
        self.who = who  # la identidad completa, para la auditoría
        self.decision: AuthzDecision | None = None  # la de la política, en cuanto se conoce
        device = principal.device if isinstance(principal, Caller) else None
        self.home_id = _home_id(principal)
        self.actor: store.Actor = "device" if device else "machine"
        self.client_id = device.id if device else None
        self.user_id = device.user_id if device else None
        self.entity_id = entity_id
        self.domain = entity_id.split(".", 1)[0]
        # Lo que manda quien llama solo se apunta si tiene forma de nombre de acción.
        self.action = action if _ACTION_NAME.fullmatch(action) else "?"

    async def finish(
        self, outcome: HaActionOutcome, reason: str | None = None, *, record: bool = True
    ) -> None:
        """Cuenta, loguea y apunta la salida. Nunca cambia la respuesta de la orden.

        `record=False` para lo que no llega a la política (`invalid`): se cuenta y se loguea,
        pero el registro solo guarda órdenes con entidad y acción válidas (y así nadie lo
        llena a base de peticiones mal hechas)."""
        ms = int((time.monotonic() - self.started) * 1000)
        gateway_stats.ha_action(outcome)
        who = self.client_id or "machine"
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
        if self.decision is not None and worth_recording(self.who, self.decision):
            await audit(
                self.who, self.decision, resource_type="ha_entity", resource_id=self.entity_id,
                outcome=outcome, duration_ms=ms, target=f"{self.domain}.{self.action}",
            )
        global _recorded_since_prune
        try:
            await asyncio.to_thread(
                store.record_action, self.home_id, self.actor, self.client_id, self.user_id,
                self.entity_id, self.action, outcome, reason,
            )
            _recorded_since_prune += 1
            if _recorded_since_prune >= ACTIONS_PRUNE_EVERY_ROWS:
                _recorded_since_prune = 0
                await asyncio.to_thread(store.prune, datetime.now(UTC))
        except Exception as e:  # noqa: BLE001 — frontera: un fallo al apuntar no cambia lo que ya pasó con la orden (HA pudo ejecutarla)
            logger.error("ha: no se pudo apuntar la acción (%s)", describe_error(e))


async def _resolve(
    order: _Order, entity: dict, body: ActionRequest
) -> tuple[catalog.ActionSpec, dict]:
    try:
        return catalog.resolve(entity, body.action, body.params)
    except catalog.UnsupportedAction:
        await order.finish("invalid", "unsupported_action", record=False)
        raise _error(422, "unsupported_action") from None
    except catalog.InvalidParams as e:
        # La clave la escribe quien llama: solo vuelve si tiene forma de nombre de parámetro.
        field = e.field if _PARAM_NAME.fullmatch(e.field) else "params"
        logger.debug("ha: parámetros inválidos field=%s error=%s", field, e.error)
        await order.finish("invalid", "invalid_params", record=False)
        raise _invalid(field, e.error) from None


# `:path` en las rutas con `entity_id`: un id con barras (`light.x/../y`) llega aquí y es el
# mismo 404 `entity_not_found`, en vez de caer en otra ruta.
# La política de HA es la vista de `authorize` sobre estas dos acciones (`safe_decide`): la ruta las
# declara y decide ella (un `confirm`, una exposición, un ajuste por entidad).
@router.post(
    "/entities/{entity_id:path}/actions",
    dependencies=[
        Depends(decides(ACTIONS["ha.entity.act"], ACTIONS["ha.entity.act.delicate"]))
    ],
)
async def post_action(
    entity_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(HOME_CONTROL)),
    who: Actor = Depends(current_actor),
) -> dict:
    # 1. Un id con forma rara no llega ni a la copia, ni a la BD, ni a HA.
    if not _ENTITY_ID.fullmatch(entity_id):
        raise _error(404, "entity_not_found")
    home: HomeAssistantHome = request.app.state.ha_home
    # El cuerpo se lee ya (es el único `await` hasta el paso 4) pero se mira después de la
    # copia y la entidad: el orden de las respuestas es el de la tabla.
    raw = await request.body()
    # 2 y 3. La copia lista y la entidad en ella (para un `limited`, solo si está expuesta).
    entity = await _visible_entity(home, entity_id, principal, who)
    body = _parse(ActionRequest, raw)
    order = _Order(principal, who, entity_id, body.action)
    # 4. El catálogo: la acción existe para esta entidad y sus parámetros valen.
    await _resolve(order, entity, body)
    # 5. La política. Leer el ajuste es un `await`: después se vuelve a mirar la copia, para
    # decidir y mandar con la entidad (y su exposición a Assist) de este mismo instante.
    overrides = await asyncio.to_thread(store.overrides, order.home_id)
    entity = await _visible_entity(home, entity_id, principal, who)
    spec, data = await _resolve(order, entity, body)
    decision = safe_decide(
        actor_kind(principal),
        catalog.level_of(spec, entity),
        _exposed(entity),
        overrides.get(entity_id),
    )
    # El motivo fino va a la auditoría; si la política falló, un deny `policy_error`.
    order.decision = decision.fine or AuthzDecision(
        "deny", "policy_error", "sensitive", action_of("delicate").id
    )
    if decision.kind == "deny":
        reason: DenyReason = decision.reason or "policy_error"
        await order.finish("denied", reason)
        raise _error(403, "action_not_allowed", reason=reason)
    if decision.kind != "allow" and not (decision.kind == "confirm" and body.confirm is True):
        await order.finish("confirmation_required")
        raise _error(409, "confirmation_required")
    # 6. Un acto sensible queda apuntado ANTES de mandarlo (fila `executing`; `finish` apunta el
    # resultado en una segunda): si no se puede apuntar, no se manda (503, sin tocar HA).
    if order.decision.level == "sensitive":
        try:
            await audit_required(
                order.who, order.decision, resource_type="ha_entity", resource_id=entity_id,
                outcome="executing", target=f"{order.domain}.{order.action}",
            )
        except AuditUnavailable:
            await order.finish("audit_unavailable")
            raise _error(503, "audit_unavailable") from None
    # HA. `call_service` comprueba el túnel antes de su primer `await`.
    try:
        await home.call_service(spec.domain, spec.service, data, entity_id)
    except HaError as e:
        if e.code == "timeout":
            await order.finish("ha_timeout")
            raise _error(504, "ha_timeout") from None
        if e.code in _UNAVAILABLE_CODES:
            await order.finish("ha_unavailable")
            raise _unavailable(home) from None
        ha_code = e.code if e.code != "error" and _HA_CODE.fullmatch(e.code) else None
        await order.finish("ha_action_failed", ha_code)
        raise _error(502, "ha_action_failed", **({"ha_code": ha_code} if ha_code else {})) from None
    await order.finish("ok")
    return {"ok": True}


@router.get("/controls", dependencies=[Depends(require(ACTIONS["ha.home.read"]))])
async def get_controls(
    request: Request,
    principal: Principal = Depends(require_any_scope(HOME_READ, HOME_CONTROL)),
    who: Actor = Depends(current_actor),
) -> dict:
    home: HomeAssistantHome = request.app.state.ha_home
    if home.status != "ready":
        raise _unavailable(home)
    overrides = await asyncio.to_thread(store.overrides, _home_id(principal))
    if home.status != "ready":  # cambió mientras se leía la BD
        raise _unavailable(home)
    actor = actor_kind(principal)
    # Quien ve la casa sin `home:control` no puede actuar: lo mismo que le diría el `POST`,
    # sin evaluar la política.
    can_act = not isinstance(principal, Caller) or HOME_CONTROL in principal.device.scopes
    if not can_act:  # cada fila sale `deny missing_scope`: queda un deny de la petición, no uno por fila
        act = ACTIONS["ha.entity.act"]
        await audit(
            who, AuthzDecision("deny", "missing_scope", act.level, act.id),
            resource_type="ha_controls",
        )
    out: dict[str, list[dict]] = {}
    for entity in home.entities():
        entity_id = entity.get("entity_id")
        specs = catalog.available(entity)
        if not isinstance(entity_id, str) or not specs:
            continue
        override = overrides.get(entity_id)
        exposed = _exposed(entity)
        if actor == "limited" and exposed is not True:
            continue  # como `/home/ha/home` y el stream: lo no expuesto no existe para él
        rows = []
        for spec in specs:
            level = catalog.level_of(spec, entity)
            decision = (
                safe_decide(actor, level, exposed, override)
                if can_act else Decision("deny", MISSING_SCOPE)
            )
            rows.append({
                "action": spec.action, "level": level,
                "decision": decision.kind, "reason": decision.reason,
            })
        out[entity_id] = rows
    return {"entities": out}


@router.get("/policies", dependencies=[Depends(require(ACTIONS["ha.policies.read"]))])
async def get_policies(principal: Principal = Depends(current_principal)) -> dict:
    rows = await asyncio.to_thread(store.list_overrides, _home_id(principal))
    # `mode` es lo guardado tal cual; `known: false` = un valor fuera del contrato (la política
    # lo trata como `blocked`), para que el panel lo señale.
    return {"policies": [{**row, "known": row["mode"] in _MODES} for row in rows]}


@router.put("/policies/{entity_id:path}")
async def put_policy(
    entity_id: str,
    request: Request,
    principal: Principal = Depends(current_principal),
    actor_: Actor = Depends(current_actor),
    decision: AuthzDecision = Depends(require(ACTIONS["ha.policies.set"])),
) -> dict:
    if not _ENTITY_ID.fullmatch(entity_id):
        raise _error(404, "entity_not_found")
    raw = await request.body()
    # Solo se ajusta una entidad que está en la copia (sin copia no se sabe si existe).
    _entity(request.app.state.ha_home, entity_id)
    body = _parse(PolicyRequest, raw)
    if body.mode not in _MODES:
        raise _invalid("mode", "choice")
    by = principal.device.id if isinstance(principal, Caller) else None
    actor: store.Actor = "device" if by else "machine"
    await asyncio.to_thread(
        store.set_override, _home_id(principal), entity_id, cast(Override, body.mode), actor, by,
        lambda s: add_audit(  # `manage`: la fila va en la transacción del ajuste
            s, actor_, decision, resource_type="ha_entity", resource_id=entity_id, target=body.mode
        ),
    )
    logger.info("ha: ajuste de entidad puesto client_id=%s mode=%s", by or "machine", body.mode)
    return {"ok": True}


@router.delete("/policies/{entity_id:path}")
async def delete_policy(
    entity_id: str,
    principal: Principal = Depends(current_principal),
    actor_: Actor = Depends(current_actor),
    decision: AuthzDecision = Depends(require(ACTIONS["ha.policies.delete"])),
) -> dict:
    # No mira la copia: la fila de una entidad que ya no está en HA se puede borrar.
    if not _ENTITY_ID.fullmatch(entity_id) or not await asyncio.to_thread(
        store.delete_override, _home_id(principal), entity_id,
        lambda s: add_audit(s, actor_, decision, resource_type="ha_entity", resource_id=entity_id),
    ):
        raise _error(404, "entity_not_found")
    by = principal.device.id if isinstance(principal, Caller) else None
    logger.info("ha: ajuste de entidad quitado client_id=%s", by or "machine")
    return {"ok": True}


def _positive_int(field: str, value: str) -> int:
    if not _POSITIVE_INT.fullmatch(value) or int(value) < 1:
        raise _invalid(field, "type")
    return int(value)


@router.get("/actions", dependencies=[Depends(require(ACTIONS["ha.actions.read"]))])
async def get_actions(
    before: str | None = None,
    limit: str | None = None,
    principal: Principal = Depends(current_principal),
) -> dict:
    # `before`: un `id` (entero positivo) o nada. `limit`: se recorta a 1..200.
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
    """La poda del registro: una al arrancar y otra cada `ACTIONS_PRUNE_EVERY_S`. La arranca
    el lifespan y la cancela su `Teardown`."""
    while True:
        try:
            removed = await asyncio.to_thread(store.prune, datetime.now(UTC))
        except Exception as e:  # noqa: BLE001 — frontera: tarea de fondo; un fallo de la poda no para el gateway y se reintenta en la siguiente
            logger.warning("ha: la poda del registro de acciones falló (%s)", describe_error(e))
        else:
            if removed:
                logger.info("ha: registro de acciones podado n=%d", removed)
        await asyncio.sleep(ACTIONS_PRUNE_EVERY_S)
