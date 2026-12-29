"""La auditoría unificada (ADR de autorización, §2.7): `audit_events`.

`record_audit` apunta una decisión de `authorize` con la identidad completa del `Actor`
(`trace_id` incluido). Solo ids y códigos: ni argumentos, ni resultados, ni texto del usuario, ni
secretos. `detail` admite solo las claves de `DETAIL_KEYS` (una lista cerrada: añadir una es una
decisión con su revisión), con valores `str`/`int`/`bool` cortos.

Contra el llenado: como mucho `DENY_ROWS_PER_MINUTE` filas de deny por actor y acción al minuto (un
actor que falla mucho una acción no oculta sus otros deny) y, al cerrarse un minuto con deny
descartados, una fila resumen (`audit.deny.suppressed`, `detail.suppressed` = cuántos) con el
siguiente apunte. Poda solo por edad (`prune`: sin un máximo por actor, que dejaría a un atacante
borrar su propio rastro).
Retención: 180 días `manage`, `sensitive` y deny; 30 días el resto (`operate` del agente).

Síncrono sobre `get_engine()`; `audit` lo llama desde un hilo y nunca levanta: un fallo al
auditar no cambia la respuesta (se cuenta y se loguea por tipo).
"""

import asyncio
import json
import logging
import threading
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final, cast

from sqlalchemy import CursorResult, and_, delete, or_
from sqlalchemy.orm.exc import StaleDataError
from sqlmodel import Session, col, select

from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import AuditEventRecord, ConversationRecord
from fogar_gateway.services.authz import Actor, Decision
from fogar_gateway.services.reconnection import describe_error

logger = logging.getLogger(__name__)

RETAIN_LONG_DAYS: Final = 180  # manage, sensitive y deny
RETAIN_SHORT_DAYS: Final = 30  # operate/read permitido (el del agente)
DENY_ROWS_PER_MINUTE: Final = 30
AUDIT_PRUNE_EVERY_S: Final = 86_400
# `role`/`was_role`/`active`/`scopes_*`: el delta de una persona o un aparato (nunca nombres);
# `role_id`/`was_role_id`: el rol propio de una persona; `permissions_*`: el delta de un rol;
# `agents`/`was_agents`: los ids de los agentes que puede usar una persona (`*` = todos);
# `pairing_id`: el código de emparejamiento usado; `stt_provider`, `tts_provider`, `stt_fallback`,
# `stt_address`, `tts_address`: los valores NUEVOS de ajustes de voz que cambia un guardado desde el
# dashboard (proveedor y `host:puerto`, nunca un secreto).
DETAIL_KEYS: Final = frozenset({
    "origin", "fp", "suppressed", "role", "was_role", "active", "scopes_added", "scopes_removed",
    "agents", "was_agents", "role_id", "was_role_id", "permissions_added", "permissions_removed",
    "pairing_id", "stt_provider", "tts_provider", "stt_fallback", "stt_address", "tts_address",
    "subject", "speaker_role",
})
SUPPRESSED_ACTION: Final = "audit.deny.suppressed"
_GATEWAY: Final = Actor("system", "owner", None, None, None, frozenset(), "http", "audit")
_TEXT_MAX: Final = 128
_DETAIL_VALUE_MAX: Final = 64
_DETAIL_MAX_BYTES: Final = 1024
_SCOPES_MAX: Final = 256  # una lista de scopes cabe entera; el resto, 64

# `failed`: no se pudo apuntar; `dropped_deny`: fila de deny descartada por el límite.
counters: Counter[str] = Counter()
_lock = threading.Lock()
_deny_minute = 0
_deny_counts: Counter[tuple[str, str | None, str | None, str]] = Counter()
_suppressed = 0  # deny descartados en el minuto en curso


def worth_recording(actor: Actor, decision: Decision) -> bool:
    """Toda decisión `sensitive` o `manage`, todo deny y toda acción por el camino del agente; no un
    `read`/`operate` permitido por HTTP (dejan log con `trace_id`)."""
    return (
        decision.effect == "deny"
        or decision.level in ("sensitive", "manage")
        or actor.channel == "agent"
    )


def _rate_limit(actor: Actor, decision: Decision, now: datetime) -> tuple[bool, int]:
    """(¿se apunta esta decisión?, deny descartados en minutos ya cerrados que faltan por resumir)."""
    global _deny_minute, _suppressed
    minute = int(now.timestamp() // 60)
    with _lock:
        closed = 0
        if minute != _deny_minute:
            closed, _suppressed = _suppressed, 0
            _deny_minute = minute
            _deny_counts.clear()
        if decision.effect != "deny":
            return True, closed
        key = (actor.kind, actor.user_id, actor.device_id, decision.action)
        if _deny_counts[key] >= DENY_ROWS_PER_MINUTE:
            counters["dropped_deny"] += 1
            _suppressed += 1
            return False, closed
        _deny_counts[key] += 1
        return True, closed


def _text(value: object | None) -> str | None:
    return None if value is None else str(value)[:_TEXT_MAX]


def _detail(detail: Mapping[str, Any] | None) -> str | None:
    """Solo claves de `DETAIL_KEYS` y valores `str`/`int`/`bool` cortos; el resto, fuera."""
    if not detail:
        return None
    kept = {
        k: (v[: _SCOPES_MAX if k.startswith(("scopes_", "permissions_")) or k in ("agents", "was_agents") else _DETAIL_VALUE_MAX] if isinstance(v, str) else v)
        for k, v in detail.items()
        if k in DETAIL_KEYS and isinstance(v, str | int | bool)
    }
    if not kept:
        return None
    text = json.dumps(kept, sort_keys=True, separators=(",", ":"))
    return text if len(text) <= _DETAIL_MAX_BYTES else json.dumps({"truncated": True})


def record_audit(
    actor: Actor,
    decision: Decision,
    *,
    resource_type: str | None = None,
    resource_id: str | None = None,
    outcome: str | None = None,
    duration_ms: int | None = None,
    conversation_id: str | None = None,
    provider_device_id: str | None = None,
    target: str | None = None,
    call_id: str | None = None,
    detail: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> bool:
    """Apunta una decisión. False si el límite de deny por actor, acción y minuto la descartó."""
    now = now or datetime.now(UTC)
    allowed, closed = _rate_limit(actor, decision, now)
    if closed:
        try:  # perder el resumen no pierde la fila de ahora
            _insert(_row(
                _GATEWAY, Decision("deny", "rate_limited", "manage", SUPPRESSED_ACTION), now=now,
                detail={"suppressed": closed},
            ))
        except Exception as e:  # noqa: BLE001 — frontera: el resumen es auxiliar
            counters["failed"] += 1
            logger.error("audit: no se pudo apuntar el resumen (%s)", describe_error(e))
    if not allowed:
        return False
    _insert(_row(
        actor, decision, now=now, resource_type=resource_type, resource_id=resource_id,
        outcome=outcome, duration_ms=duration_ms, conversation_id=conversation_id,
        provider_device_id=provider_device_id, target=target, call_id=call_id, detail=detail,
    ))
    return True


def _insert(row: AuditEventRecord) -> None:
    with Session(get_engine()) as session:
        session.add(row)
        session.commit()


def _row(
    actor: Actor,
    decision: Decision,
    *,
    now: datetime,
    resource_type: str | None = None,
    resource_id: str | None = None,
    outcome: str | None = None,
    duration_ms: int | None = None,
    conversation_id: str | None = None,
    provider_device_id: str | None = None,
    target: str | None = None,
    call_id: str | None = None,
    detail: Mapping[str, Any] | None = None,
) -> AuditEventRecord:
    if actor.speaker is not None:  # quién habló en el aparato del turno (guest/member), nunca un texto
        detail = {**(detail or {}), "speaker_role": actor.speaker}
    return AuditEventRecord(
        ts=now, trace_id=actor.trace_id[:_TEXT_MAX], home_id=actor.home_id,
        actor_kind=actor.kind, user_id=actor.user_id, role=actor.role, device_id=actor.device_id,
        channel=actor.channel, agent_id=_text(actor.agent_id), run_id=_text(actor.run_id),
        action=decision.action[:_TEXT_MAX], level=decision.level, resource_type=_text(resource_type),
        resource_id=_text(resource_id), effect=decision.effect, reason=decision.reason,
        outcome=_text(outcome), duration_ms=duration_ms, conversation_id=_text(conversation_id),
        provider_device_id=_text(provider_device_id), target=_text(target), call_id=_text(call_id),
        detail=_detail(detail),
    )


def audit_sync(actor: Actor, decision: Decision, **fields: Any) -> None:
    """`record_audit` desde un hilo (una ruta síncrona): un fallo no cambia lo que ya se decidió."""
    try:
        record_audit(actor, decision, **fields)
    except Exception as e:  # noqa: BLE001 — frontera: auditar no cambia lo que ya se decidió
        counters["failed"] += 1
        logger.error("audit: no se pudo apuntar (%s)", describe_error(e))


async def audit(actor: Actor, decision: Decision, **fields: Any) -> None:
    """`audit_sync` desde una ruta asíncrona: en un hilo."""
    await asyncio.to_thread(audit_sync, actor, decision, **fields)


class AuditUnavailable(Exception):
    """No se pudo apuntar lo que no debe ejecutarse sin rastro (`audit_required`)."""


def audit_required_sync(actor: Actor, decision: Decision, **fields: Any) -> None:
    """Como `audit_sync`, pero un fallo sube como `AuditUnavailable`: para lo que no se ejecuta si
    no queda apuntado antes y no tiene una transacción propia donde escribir la fila (`add_audit`)."""
    try:
        record_audit(actor, decision, **fields)
    except Exception as e:  # noqa: BLE001 — frontera: se cuenta y se loguea por tipo
        counters["failed"] += 1
        logger.error("audit: no se pudo apuntar (%s)", describe_error(e))
        raise AuditUnavailable from None


async def audit_required(actor: Actor, decision: Decision, **fields: Any) -> None:
    """`audit_required_sync` desde una ruta asíncrona (un acto sensible o `manage` sin transacción propia)."""
    await asyncio.to_thread(audit_required_sync, actor, decision, **fields)


def add_audit(session: Session, actor: Actor, decision: Decision, **fields: Any) -> None:
    """La fila de un `manage` en la sesión del cambio: se confirma o se deshace con él (ADR §2.7: sin
    rastro no hay cambio). Sube `AuditUnavailable` si no se puede preparar; si el `commit` falla, la
    fila se va con el cambio. Síncrono: la ruta lo llama dentro de su hilo."""
    try:
        session.add(_row(actor, decision, now=datetime.now(UTC), **fields))
        session.flush()
    except StaleDataError:
        # Not an audit failure: the flush also writes the change, whose row went away since it
        # was read (#379). The app answers 404; no false alarm, no counter.
        raise
    except Exception as e:  # noqa: BLE001 — frontera: se cuenta y se loguea por tipo
        counters["failed"] += 1
        logger.error("audit: no se pudo apuntar (%s)", describe_error(e))
        raise AuditUnavailable from None


def foreign_conversations(
    session: Session, viewer: Actor, ids: Collection[str]
) -> Callable[[str | None], bool]:
    """¿Es `conversation_id` una conversación privada de otra persona (o una que ya no existe: no se
    puede probar que no lo fuera), o una común con un agente que quien mira no puede usar? Para enmascarar sus ids en lo que lee un admin (`/home/audit`,
    `/home/tools/calls`): el mismo criterio en los dos sitios. La máquina las ve todas."""
    seen: set[str] = set()
    if ids and viewer.kind != "system":
        found = session.exec(
            select(ConversationRecord.id, ConversationRecord.owner_user_id, ConversationRecord.agent).where(
                col(ConversationRecord.id).in_(ids)
            )
        ).all()
        seen = {
            cid
            for cid, owner, agent in found
            if (owner is None and (viewer.agents is None or agent.lower() in viewer.agents))
            or (owner is not None and owner == viewer.user_id)
        }

    def foreign(conversation_id: str | None) -> bool:
        if conversation_id is None or viewer.kind == "system":
            return False
        return conversation_id not in seen

    return foreign


def list_events(viewer: Actor, before_id: int | None, limit: int) -> list[dict[str, Any]]:
    """La auditoría, la más nueva primero, para quien la lee (`GET /home/audit`). Privacidad (ADR
    §2.7): un admin la ve, pero no los ids de las conversaciones privadas de otra persona (ni de una
    que ya no existe: no se puede probar que no lo fuera); se enmascaran (`null` + `masked`). La
    máquina las ve todas, como en `/conversations`."""
    with Session(get_engine()) as session:
        query = select(AuditEventRecord).order_by(col(AuditEventRecord.id).desc()).limit(limit)
        if before_id is not None:
            query = query.where(col(AuditEventRecord.id) < before_id)
        rows = list(session.exec(query).all())
        ids = {r.conversation_id for r in rows if r.conversation_id}
        ids |= {r.resource_id for r in rows if r.resource_type == "conversation" and r.resource_id}
        foreign = foreign_conversations(session, viewer, ids)

    out = []
    for r in rows:
        event = r.model_dump()
        event["ts"] = r.ts.replace(tzinfo=r.ts.tzinfo or UTC).isoformat()
        event["detail"] = json.loads(r.detail) if r.detail else None
        hide_conversation = foreign(r.conversation_id)
        hide_resource = r.resource_type == "conversation" and foreign(r.resource_id)
        if hide_conversation:
            event["conversation_id"] = None
        if hide_resource:
            event["resource_id"] = None
        event["masked"] = hide_conversation or hide_resource
        out.append(event)
    return out


def prune(now: datetime) -> int:
    """Poda por edad: fuera lo de más de 180 días y lo permitido (`read`/`operate`) de más de 30.
    Devuelve cuántas filas borró."""
    now = now.astimezone(UTC)
    long_cut = now - timedelta(days=RETAIN_LONG_DAYS)
    short_cut = now - timedelta(days=RETAIN_SHORT_DAYS)
    with Session(get_engine()) as session:
        result = session.execute(
            delete(AuditEventRecord).where(
                or_(
                    col(AuditEventRecord.ts) < long_cut,
                    and_(
                        col(AuditEventRecord.ts) < short_cut,
                        col(AuditEventRecord.effect) != "deny",
                        col(AuditEventRecord.level).in_(("read", "operate")),
                    ),
                )
            )
        )
        session.commit()
    return cast("CursorResult[Any]", result).rowcount


async def prune_audit_loop() -> None:
    """La poda: una al arrancar y otra cada `AUDIT_PRUNE_EVERY_S`. La arranca el lifespan y la
    cancela su `Teardown`."""
    while True:
        try:
            removed = await asyncio.to_thread(prune, datetime.now(UTC))
        except Exception as e:  # noqa: BLE001 — frontera: tarea de fondo; un fallo se reintenta en la siguiente
            logger.warning("audit: la poda falló (%s)", describe_error(e))
        else:
            if removed:
                logger.info("audit: auditoría podada n=%d", removed)
        await asyncio.sleep(AUDIT_PRUNE_EVERY_S)
