"""Temporizadores, recordatorios y los avisos que dejan (vault: JGW Spec 2026-12-25).

`Automations` (`app.state.automations`) es la única vía para crear, listar y cancelar: la usan las
rutas y las herramientas del agente. Se llama desde el event loop: escribe en un hilo y después
despierta el reloj y publica por `/events`.

El reloj (`run`) es una sola tarea: duerme hasta la próxima hora, como mucho `MAX_SLEEP_S` (por si
salta el reloj del sistema). Cada disparo es una transacción con la escritura ya tomada: el aviso y
la próxima hora se guardan juntos y solo si sigue activa, así que ni un reinicio ni una cancelación a
la vez lo pierden o lo duplican. Se reparte después de guardar; lo que no llegue está en `/notices`.

Un encargo al agente (`order`) no avisa al vencer: deja una ejecución pendiente (`automation_runs`), que
lanza `services/orders.py` sin que el reloj espere, y el aviso sale cuando acaba o necesita permiso.

El texto es dato personal: nunca en un log, un error ni `audit_events`.
"""

import asyncio
import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Final, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, or_
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, col, select

from fogar_gateway.db.database import get_engine, write_lock
from fogar_gateway.db.models import (
    AutomationRecord,
    AutomationRunRecord,
    ClientRecord,
    ConversationRecord,
    HomeRecord,
    MembershipRecord,
    NoticeRecord,
    UserRecord,
)
from fogar_gateway.models.schemas import Client
from fogar_gateway.services.audit import audit
from fogar_gateway.services.authz import Actor, Decision
from fogar_gateway.services.db_client import effective_scopes
from fogar_gateway.services.events import EventHub
from fogar_gateway.services.notify_device import (
    home_device_ok,
    notify_client_for,
    personal_device_ok,
)
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.roles import custom_permissions
from fogar_gateway.services.schedule import DAYS, load_zone, next_occurrence
from fogar_gateway.services.scopes import CONVERSATIONS_READ
from fogar_gateway.services.text import clean_display

logger = logging.getLogger(__name__)

TEXT_MAX: Final = 500
MAX_ACTIVE: Final = 100  # por persona, y otras tantas del hogar
MAX_UNSEEN: Final = 200  # avisos sin ver por persona, y otros tantos del hogar: sale el más antiguo
MAX_AHEAD: Final = timedelta(days=366)  # «hasta un año», también en uno bisiesto
RING_FOR: Final = timedelta(minutes=10)  # cuánto después de su hora puede sonar un temporizador
ONCE_WAITS: Final = timedelta(days=1)  # cuánto espera un encargo de una sola vez a poder lanzarse
LATE_AFTER: Final = timedelta(seconds=60)
KEEP: Final = timedelta(days=30)
MAX_SLEEP_S: Final = 60.0
RETRY_S: Final = 5.0  # tras un fallo: lo vencido sigue vencido y sin esto no dormiría
PRUNE_EVERY: Final = timedelta(days=1)
ORDER_TEXT_MAX: Final = 2000
NAME_MAX: Final = 80
MAX_ORDERS: Final = 10  # encargos de una persona, también los que están en pausa
MAX_RUNS_DAY: Final = 24  # ejecuciones de una persona en un día del hogar
MAX_EVERY_H: Final = 168
LIVE_RUNS: Final = ("pending", "running", "waiting")
# Lo que se elige en cada encargo; lo primero es lo que vale si nadie dice nada.
ORDER_OPTIONS: Final[Mapping[str, tuple[str, ...]]] = {
    "notify": ("always", "news"),
    "voice": ("none", "short", "full"),
    "card": ("auto", "sticky"),
    "permission": ("wait", "skip"),
    "chat": ("same", "new"),
}
FIRED_ACTION: Final = "automations.fired"  # en la auditoría: nadie la pide, así que no se registra

_LOCAL = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2})?")
_FIELDS: Final = frozenset({"kind", "text", "in_s", "at", "days"})
_ORDER_FIELDS: Final = _FIELDS | {"name", "every_h", "options"}

_now: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731 — los tests lo cambian


class AutomationError(Exception):
    """No se crea. `code`: `invalid_automation`, `in_the_past`, `timezone_not_set`,
    `automations_limit`; de un encargo, `private_only`, `orders_limit` y los de `services/orders.py`; al
    posponer, `notice_not_found` y `notice_seen`. Nunca lo que se mandó."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Viewer:
    """Qué filas se ven y se tocan: las de esos dueños (None = las del hogar) en ese hogar. Una del
    hogar pedida en una conversación de un agente que no se puede usar no se ve, como ella."""

    home_id: str
    owners: frozenset[str | None]
    agents: frozenset[str] | None = None  # None = todos

    @classmethod
    def of(cls, client: Client) -> "Viewer":
        """Un aparato: lo del hogar y, si es personal, lo de su persona."""
        return cls(client.home_id, frozenset({None, client.user_id}), client.agents)

    def where(self, table: type[AutomationRecord] | type[NoticeRecord]) -> tuple[Any, ...]:
        """Su hogar y sus dueños, en SQL: lo de otros no cuesta nada. Falta el agente (`sees`)."""
        mine = [owner for owner in self.owners if owner is not None]
        owner: Any = col(table.owner_user_id).in_(mine)
        if None in self.owners:
            owner = or_(owner, col(table.owner_user_id).is_(None))
        return table.home_id == self.home_id, owner

    def sees(self, row: "AutomationRow | NoticeRow") -> bool:
        return (
            row.home_id == self.home_id
            and row.owner_user_id in self.owners
            and (
                row.owner_user_id is not None
                or row.agent is None
                or self.agents is None
                or row.agent in self.agents
            )
        )


@dataclass(frozen=True)
class RunRow:
    id: str
    status: str
    error: str | None
    due_at: datetime
    ended_at: datetime | None


@dataclass(frozen=True)
class AutomationRow:
    id: str
    home_id: str
    owner_user_id: str | None
    conversation_id: str | None
    agent: str | None  # el de su conversación
    client_id: str | None
    client_name: str | None
    kind: str
    text: str | None
    duration_s: int | None
    local_time: str | None
    days: tuple[str, ...]
    next_at: datetime
    status: str
    created_at: datetime
    # Solo de un encargo:
    name: str | None = None
    every_h: int | None = None
    options: Mapping[str, str] | None = None
    chat_id: str | None = None
    pause_reason: str | None = None
    run: RunRow | None = None  # la última


@dataclass(frozen=True)
class NoticeRow:
    id: str
    home_id: str
    owner_user_id: str | None
    conversation_id: str | None
    agent: str | None
    kind: str
    text: str | None
    due_at: datetime
    ring_until: datetime | None
    ring_client_id: str | None  # el aparato que debe sonar ahora
    automation_id: str | None  # de cuál viene; None si ya no existe
    # Solo de un encargo:
    outcome: str | None = None
    sticky: bool = False
    spoken: str | None = None


def iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _owner(row: AutomationRow | NoticeRow) -> str:
    return "home" if row.owner_user_id is None else "person"


def view_automation(row: AutomationRow, client_id: str | None) -> dict[str, Any]:
    """El `Automation` del contrato, para el aparato `client_id`."""
    view = {
        "id": row.id,
        "kind": row.kind,
        "text": row.text,
        "next_at": iso(row.next_at),
        "duration_s": row.duration_s,
        "local_time": row.local_time,
        "days": list(row.days),
        "owner": _owner(row),
        "conversation": row.conversation_id,
        "device": None if row.client_name is None else {
            "id": row.client_id, "name": row.client_name, "self": row.client_id == client_id,
        },
        "created_at": iso(row.created_at),
    }
    if row.kind != "order":
        return view
    run = row.run
    return {
        **view,
        "name": row.name, "every_h": row.every_h, "options": row.options, "chat": row.chat_id,
        "status": row.status, "pause_reason": row.pause_reason,
        "run": None if run is None else {
            "id": run.id, "status": run.status, "error": run.error, "due_at": iso(run.due_at),
            "ended_at": iso(run.ended_at) if run.ended_at is not None else None,
        },
    }


def view_notice(row: NoticeRow, client_id: str | None) -> dict[str, Any]:
    """El `Notice` del contrato, para el aparato `client_id` y para ahora."""
    view = {
        "id": row.id,
        "automation_id": row.automation_id,
        "kind": row.kind,
        "text": row.text,
        "due_at": iso(row.due_at),
        "late": _now() - row.due_at > LATE_AFTER,
        "ring": row.ring_client_id is not None and row.ring_client_id == client_id,
        "ring_until": iso(row.ring_until) if row.ring_until is not None else None,
        "owner": _owner(row),
        "conversation": row.conversation_id,
    }
    if row.kind != "order":
        return view
    return {**view, "outcome": row.outcome, "card": "sticky" if row.sticky else "auto"}


_ORDER_SPOKEN: Final[Mapping[str, str]] = {
    "done": "{}: ya está",
    "waiting": "{} necesita tu permiso",
    "failed": "{}: no se ha podido terminar",
    "unconfirmed": "{} se cortó a medias",
    "paused": "{} está en pausa",
    "limit": "{}: hoy ya no quedan ejecuciones",
}


def spoken_text(row: NoticeRow) -> str:
    """Lo que se dice en voz alta."""
    if row.kind == "order":
        return row.spoken or _ORDER_SPOKEN[row.outcome or "done"].format(row.text)
    return row.text or "Ha terminado el temporizador"


# -- lo que se pide ---------------------------------------------------------------------


@dataclass(frozen=True)
class _Spec:
    kind: str
    text: str | None
    in_s: int | None
    local: datetime | None
    days: tuple[str, ...]
    name: str | None = None
    every_h: int | None = None
    options: Mapping[str, str] | None = None


def _clean(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AutomationError("invalid_automation")
    text = clean_display(value, len(value) + 1) or None
    if text is not None and len(text) > limit:
        raise AutomationError("invalid_automation")
    return text


def _order_extras(fields: Mapping[str, Any]) -> dict[str, Any]:
    """`name`, `every_h` y `options` (con sus valores por defecto) de un encargo."""
    name, every_h, options = _clean(fields.get("name"), NAME_MAX), fields.get("every_h"), fields.get("options")
    options = {} if options is None else options
    if (
        name is None or not isinstance(options, dict)
        or any(not isinstance(v, str) or v not in ORDER_OPTIONS.get(k, ()) for k, v in options.items())
        or (every_h is not None and (
            type(every_h) is not int or not 1 <= every_h <= MAX_EVERY_H
            or fields.get("in_s") is not None or fields.get("days")
        ))
    ):
        raise AutomationError("invalid_automation")
    return {
        "name": name, "every_h": every_h,
        "options": {k: options.get(k, values[0]) for k, values in ORDER_OPTIONS.items()},
    }


def _parse(fields: Mapping[str, Any]) -> _Spec:
    """Los campos de `POST /automations`, sin mirar la hora. Todo fallo es `invalid_automation`."""
    invalid = AutomationError("invalid_automation")
    kind, text, in_s, at = (fields.get(k) for k in ("kind", "text", "in_s", "at"))
    days = fields["days"] if fields.get("days") is not None else []
    order = kind == "order"
    if not set(fields) <= (_ORDER_FIELDS if order else _FIELDS) or kind not in ("timer", "reminder", "order"):
        raise invalid
    text = _clean(text, ORDER_TEXT_MAX if order else TEXT_MAX)
    if kind != "timer" and text is None:
        raise invalid
    extras = _order_extras(fields) if order else {}
    if not isinstance(days, list) or any(not isinstance(d, str) or d not in DAYS for d in days):
        raise invalid
    if extras.get("every_h") is not None and at is None:
        return _Spec(kind, text, None, None, (), **extras)
    if (in_s is None) == (at is None) or (in_s is not None and days) or (kind == "timer" and at):
        raise invalid
    if in_s is not None:
        if type(in_s) is not int or not 1 <= in_s <= MAX_AHEAD.total_seconds():
            raise invalid
        return _Spec(kind, text, in_s, None, (), **extras)
    if not isinstance(at, str) or not _LOCAL.fullmatch(at):
        raise invalid
    try:
        local = datetime.fromisoformat(at)
    except ValueError:
        raise invalid from None
    return _Spec(kind, text, None, local, tuple(d for d in DAYS if d in days), **extras)


def _first_at(spec: _Spec, zone: ZoneInfo | None, now: datetime) -> datetime:
    if spec.in_s is not None:
        # Segundos enteros, hacia arriba: nunca suena antes de lo pedido.
        at = now + timedelta(seconds=spec.in_s)
        return at.replace(microsecond=0) + timedelta(seconds=1 if at.microsecond else 0)
    if spec.local is None:
        assert spec.every_h is not None
        return now.replace(microsecond=0) + timedelta(hours=spec.every_h)
    if zone is None:
        raise AutomationError("timezone_not_set")
    # Con margen para cualquier zona, y antes de convertir: un año 1 o 9999 no cabe en UTC.
    wall = now.replace(tzinfo=None)
    if spec.local > wall + MAX_AHEAD + timedelta(days=2):
        raise AutomationError("invalid_automation")
    if not spec.days and spec.local < wall - timedelta(days=2):
        raise AutomationError("in_the_past")
    at = next_occurrence(spec.local, spec.days, zone, now)
    if at <= now:
        raise AutomationError("in_the_past")
    if at > now + MAX_AHEAD:
        raise AutomationError("invalid_automation")
    return at


def _insert(
    session: Session, spec: _Spec, *, home_id: str, owner_user_id: str | None,
    created_by_user_id: str | None, client_id: str | None, conversation_id: str | None,
    request_key: str, agent: str | None = None,
) -> AutomationRow:
    """Mira la hora y el cupo de su dueño, la añade y guarda la transacción entera."""
    if spec.kind == "order":
        if agent is None:
            raise AutomationError("private_only")
        _require_own_device(session, client_id, owner_user_id)
    now = _now()
    home = session.get(HomeRecord, home_id)
    at = _first_at(spec, load_zone(home.timezone if home else None), now)
    active = session.exec(
        select(func.count()).select_from(AutomationRecord).where(
            AutomationRecord.home_id == home_id,
            AutomationRecord.owner_user_id == owner_user_id,
            AutomationRecord.status == "active",
        )
    ).one()
    if active >= MAX_ACTIVE:
        raise AutomationError("automations_limit")
    if spec.kind == "order" and session.exec(
        select(func.count()).select_from(AutomationRecord).where(
            AutomationRecord.owner_user_id == owner_user_id, AutomationRecord.kind == "order",
            col(AutomationRecord.status).in_(("active", "paused")),
        )
    ).one() >= MAX_ORDERS:
        raise AutomationError("orders_limit")
    record = AutomationRecord(
        home_id=home_id, owner_user_id=owner_user_id, created_by_user_id=created_by_user_id,
        client_id=client_id, conversation_id=conversation_id, kind=spec.kind, text=spec.text,
        next_at=at, request_key=request_key, created_at=now, agent=agent,
    )
    _set_spec(record, spec)
    session.add(record)
    session.commit()
    return _automation_rows(session, AutomationRecord.id == record.id)[0]


def _require_own_device(session: Session, client_id: str | None, owner_user_id: str | None) -> None:
    """Un encargo corre en nombre de un aparato de su persona: ni del hogar ni de otra."""
    client = session.get(ClientRecord, client_id) if client_id is not None else None
    if owner_user_id is None or client is None or client.user_id != owner_user_id:
        raise AutomationError("private_only")


_WHEN: Final = frozenset({"in_s", "at", "days", "every_h"})


def _change(session: Session, record: AutomationRecord, changes: Mapping[str, Any]) -> None:
    paused, options = changes.get("paused"), changes.get("options", {})
    if (
        not changes or not set(changes) <= (_ORDER_FIELDS - {"kind"}) | {"paused"}
        or not isinstance(options, dict) or ("paused" in changes and type(paused) is not bool)
    ):
        raise AutomationError("invalid_automation")
    when: Mapping[str, Any] = {k: v for k, v in changes.items() if k in _WHEN}
    moved = bool(when)
    if not moved:
        when = (
            {"every_h": record.every_h} if record.every_h is not None
            else {"at": record.local_time, "days": list(_days(record))} if record.local_time is not None
            else {"in_s": record.duration_s}
        )
    spec = _parse({
        "kind": "order", "name": changes.get("name", record.name), "text": changes.get("text", record.text),
        "options": {**order_options(record), **options}, **when,
    })
    now = _now()
    _set_spec(record, spec)
    if moved or (paused is False and record.next_at <= now):
        # Al reanudar, una de una sola vez cuya hora ya pasó necesita otra.
        if not moved and not spec.days and spec.every_h is None:
            raise AutomationError("in_the_past")
        home = session.get(HomeRecord, record.home_id)
        record.next_at = _first_at(spec, load_zone(home.timezone if home else None), now)
    if paused is True:
        record.status, record.pause_reason = "paused", "person"
        run = live_run(session, record.id)
        if run is not None and run.status == "pending":
            run.status, run.error, run.ended_at = "failed", "paused", now
    elif paused is False:
        record.status, record.pause_reason = "active", None


def _set_spec(record: AutomationRecord, spec: _Spec) -> None:
    record.text, record.duration_s, record.days = spec.text, spec.in_s, ",".join(spec.days)
    # Cada N horas va por tiempo transcurrido: sin hora local, un cambio de zona no la mueve.
    local = spec.local if spec.every_h is None else None
    record.local_time = local.isoformat() if local is not None else None
    record.name, record.every_h = spec.name, spec.every_h
    record.options = json.dumps(spec.options) if spec.options is not None else None


# -- lectura ----------------------------------------------------------------------------


def order_options(record: AutomationRecord) -> dict[str, str]:
    saved = json.loads(record.options or "{}")
    return {k: saved.get(k, values[0]) for k, values in ORDER_OPTIONS.items()}


def _last_run(session: Session, automation_id: str) -> RunRow | None:
    run = session.exec(
        select(AutomationRunRecord).where(AutomationRunRecord.automation_id == automation_id)
        .order_by(col(AutomationRunRecord.created_at).desc()).limit(1)
    ).first()
    return None if run is None else RunRow(run.id, run.status, run.error, run.due_at, run.ended_at)


def live_run(session: Session, automation_id: str) -> AutomationRunRecord | None:
    return session.exec(select(AutomationRunRecord).where(
        AutomationRunRecord.automation_id == automation_id,
        col(AutomationRunRecord.status).in_(LIVE_RUNS),
    )).first()


def _automation_rows(session: Session, *where: Any) -> list[AutomationRow]:
    found = session.exec(
        select(  # la conversación pudo eliminarse: queda su agente en la automatización
            AutomationRecord, ClientRecord.name,
            func.coalesce(ConversationRecord.agent, AutomationRecord.agent),
        )
        .join(
            ClientRecord,
            (col(ClientRecord.id) == AutomationRecord.client_id)
            & col(ClientRecord.retired_at).is_(None),
            isouter=True,
        )
        .join(
            ConversationRecord,
            col(ConversationRecord.id) == AutomationRecord.conversation_id,
            isouter=True,
        )
        .where(*where)
        .order_by(col(AutomationRecord.next_at), col(AutomationRecord.id))
    ).all()
    return [
        AutomationRow(
            a.id, a.home_id, a.owner_user_id, a.conversation_id, agent.lower() if agent else None,
            a.client_id, name, a.kind, a.text, a.duration_s, a.local_time, _days(a), a.next_at,
            a.status, a.created_at, a.name, a.every_h,
            order_options(a) if a.kind == "order" else None, a.chat_id, a.pause_reason,
            _last_run(session, a.id) if a.kind == "order" else None,
        )
        for a, name, agent in found
    ]


def _notice_rows(session: Session, *where: Any) -> list[NoticeRow]:
    found = session.exec(
        select(NoticeRecord, func.coalesce(ConversationRecord.agent, AutomationRecord.agent))
        .join(
            AutomationRecord, col(AutomationRecord.id) == NoticeRecord.automation_id, isouter=True,
        )
        .join(
            ConversationRecord,
            col(ConversationRecord.id) == NoticeRecord.conversation_id,
            isouter=True,
        )
        .where(*where)
        .order_by(col(NoticeRecord.due_at), col(NoticeRecord.id))
    ).all()
    return [
        NoticeRow(
            n.id, n.home_id, n.owner_user_id, n.conversation_id, agent.lower() if agent else None,
            n.kind, n.text, n.due_at, n.ring_until, _ring_device(session, n),
            n.automation_id, n.outcome, n.sticky, n.spoken,
        )
        for n, agent in found
    ]


def _days(record: AutomationRecord) -> tuple[str, ...]:
    return tuple(record.days.split(",")) if record.days else ()


def _reads_notices(session: Session, home_id: str, client: ClientRecord) -> bool:
    """Ese aparato puede pedir `GET /notices`: lo que se le concedió y lo que permite hoy el rol de su
    persona. Basta el scope: el permiso `chat` da a la vez este y `notices.read`."""
    m = session.get(MembershipRecord, (client.user_id, home_id)) if client.user_id else None
    return CONVERSATIONS_READ in effective_scopes(client, m, custom_permissions(session, m))


def _ring_device(session: Session, notice: NoticeRecord) -> str | None:
    """Dónde suena ahora: el aparato donde se pidió si aún vale (aunque tenga los avisos apagados:
    lo pidió la persona) o, si no, el dispositivo de avisos si los tiene encendidos.
    Ninguno de los dos vale si no puede leer avisos."""
    if notice.seen_at is not None or (notice.ring_until is not None and notice.ring_until <= _now()):
        return None
    if notice.kind == "order" and notice.voice in (None, "none"):
        return None
    home, owner, target = notice.home_id, notice.owner_user_id, notice.target_client_id
    if target is not None and (
        home_device_ok(session, home, target)
        if owner is None
        else personal_device_ok(session, owner, home, target)
    ) and _reads_notices(session, home, session.get_one(ClientRecord, target)):
        return target
    chosen = notify_client_for(session, home, owner)
    record = session.get(ClientRecord, chosen) if chosen is not None else None
    if record is None or not record.push_enabled or not _reads_notices(session, home, record):
        return None
    return record.id


# -- el servicio ------------------------------------------------------------------------


@dataclass(frozen=True)
class _Fired:
    automation: AutomationRow
    notice: NoticeRow | None  # None: ya había avisado, o su persona está desactivada
    replaced: list[NoticeRow]  # los anteriores de la misma que nadie vio: ya vistos


class Automations:
    """La instancia única (`app.state.automations`). Sus métodos, desde el event loop."""

    def __init__(self, events: EventHub) -> None:
        self._events = events
        self._wake = asyncio.Event()
        self._pruned_at: datetime | None = None
        self._seen_ids: set[str] = set()  # los vistos desde que empezó el último disparo
        # Síncrono, en el event loop: el aparato donde debe sonar un aviso recién repartido.
        self.on_ring: Callable[[str], None] | None = None
        # Los dos de `Orders`: hay una ejecución pendiente, y se canceló un encargo.
        self.on_order: Callable[[], None] | None = None
        self.on_cancelled: Callable[[str], None] | None = None
        self.busy_chats: set[str] = set()  # donde corre ahora un encargo: el agente no toca automatismos

    async def create(
        self,
        fields: Mapping[str, Any],
        *,
        home_id: str,
        owner_user_id: str | None,
        created_by_user_id: str | None,
        client_id: str | None,
        conversation_id: str | None,
        request_key: str,
        agent: str | None = None,
    ) -> tuple[AutomationRow, bool]:
        """Crea la que piden `fields` (`kind`, `text`, `in_s`, `at`, `days`, sin validar) o devuelve
        la que ya creó esa `request_key`, con False. Lanza `AutomationError`. `request_key` debe
        llevar dentro quién la pide: con la de otro se devolvería lo suyo. `agent`: el que hará un
        encargo, el de la conversación donde se pide."""
        spec = _parse(fields)
        loop = asyncio.get_running_loop()

        def insert() -> tuple[AutomationRow, bool]:
            with Session(get_engine()) as session:
                write_lock(session)
                # Antes que la hora y el límite: un reintento de algo ya creado nunca falla.
                known = _automation_rows(session, AutomationRecord.request_key == request_key)
                if known:
                    return known[0], False
                row = _insert(
                    session, spec,
                    home_id=home_id, owner_user_id=owner_user_id,
                    created_by_user_id=created_by_user_id, client_id=client_id,
                    conversation_id=conversation_id, request_key=request_key, agent=agent,
                )
            # Desde aquí: si quien llama se corta (el tope de una herramienta), el reloj se entera igual.
            loop.call_soon_threadsafe(self._changed, row)
            return row, True

        return await asyncio.to_thread(insert)

    async def list_active(self, viewer: Viewer) -> list[AutomationRow]:
        """Las activas que ve, por su próxima hora; de los encargos, también los que están en pausa o con
        una ejecución sin acabar."""

        def read() -> list[AutomationRow]:
            with Session(get_engine()) as session:
                return _automation_rows(
                    session,
                    *viewer.where(AutomationRecord),
                    or_(
                        col(AutomationRecord.status).in_(("active", "paused")),
                        (col(AutomationRecord.status) == "ended") & col(AutomationRecord.id).in_(
                            select(AutomationRunRecord.automation_id).where(
                                col(AutomationRunRecord.status).in_(LIVE_RUNS)
                            )
                        ),
                    ),
                )

        return [row for row in await asyncio.to_thread(read) if viewer.sees(row)]

    async def cancel(self, viewer: Viewer, automation_id: str) -> bool:
        """False si no existe, no la ve o ya terminó; repetirlo sobre una cancelada es True."""
        loop = asyncio.get_running_loop()

        def write() -> bool:
            with Session(get_engine()) as session:
                write_lock(session)
                rows = _automation_rows(session, AutomationRecord.id == automation_id)
                if not rows or not viewer.sees(rows[0]):
                    return False
                run = live_run(session, automation_id)
                if rows[0].status == "ended" and run is None:
                    return False
                if rows[0].status == "cancelled":
                    return True
                record = session.get_one(AutomationRecord, automation_id)
                record.status, record.ended_at = "cancelled", _now()
                asking: list[NoticeRow] = []
                if run is not None:
                    run.status, run.error, run.ended_at = "failed", "cancelled", _now()
                    # El que pedía permiso ya no sirve para nada.
                    asking = _notice_rows(
                        session, NoticeRecord.run_id == run.id, col(NoticeRecord.seen_at).is_(None)
                    )
                    for row in asking:
                        session.get_one(NoticeRecord, row.id).seen_at = _now()
                session.commit()
            loop.call_soon_threadsafe(self._changed, rows[0])  # como en `create`
            loop.call_soon_threadsafe(self.notices_seen, asking)
            if run is not None and self.on_cancelled is not None:
                loop.call_soon_threadsafe(self.on_cancelled, automation_id)
            return True

        return await asyncio.to_thread(write)

    async def edit_order(
        self, viewer: Viewer, automation_id: str, client_id: str | None,
        write: Callable[[Session, AutomationRecord], None], *, any_status: bool = False,
        notices: Sequence[str] = (), agent: str | None = None,
    ) -> AutomationRow:
        """`write` sobre un encargo que ve, en una transacción, y el encargo como queda (publica como vistos
        los avisos `notices`, leídos después). `client_id` debe ser un aparato de su dueño y desde entonces corre en
        su nombre. `any_status`: también uno de una sola vez que ya venció. `agent`: solo si es de ese agente.
        Lanza `AutomationError`."""
        loop = asyncio.get_running_loop()

        def run() -> AutomationRow:
            with Session(get_engine()) as session:
                write_lock(session)
                rows = _automation_rows(session, AutomationRecord.id == automation_id)
                if not rows or not viewer.sees(rows[0]) or rows[0].kind != "order" or (
                    rows[0].status not in (("active", "paused", "ended") if any_status else ("active", "paused"))
                ):
                    raise AutomationError("automation_not_found")
                record = session.get_one(AutomationRecord, automation_id)
                if agent is not None and agent.lower() != (record.agent or "").lower():
                    raise AutomationError("automation_not_found")
                _require_own_device(session, client_id, record.owner_user_id)
                record.client_id = client_id
                write(session, record)
                session.commit()
                row = _automation_rows(session, AutomationRecord.id == automation_id)[0]
                seen = _notice_rows(session, col(NoticeRecord.id).in_(notices)) if notices else []
            loop.call_soon_threadsafe(self._changed, row)  # como en `create`
            loop.call_soon_threadsafe(self.notices_seen, seen)
            return row

        return await asyncio.to_thread(run)

    async def change_order(
        self, viewer: Viewer, automation_id: str, changes: Mapping[str, Any], client_id: str | None,
        *, agent: str | None = None,
    ) -> AutomationRow:
        """Cambia lo que traiga `changes` (los campos de crear menos `kind`, y `paused`). Las opciones que
        no se nombran se quedan; el horario se cambia entero. Lanza `AutomationError`."""

        def write(session: Session, record: AutomationRecord) -> None:
            _change(session, record, changes)

        return await self.edit_order(viewer, automation_id, client_id, write, agent=agent)

    def notices_seen(self, rows: Sequence[NoticeRow]) -> None:
        for row in rows:
            self._seen(row)

    async def timezone_changed(self, home_id: str) -> None:
        """Tras guardar una zona nueva (`move_to_timezone`): despierta el reloj y avisa."""

        def read() -> list[AutomationRow]:
            with Session(get_engine()) as session:
                return _automation_rows(session, *_by_local_time(home_id))

        if rows := await asyncio.to_thread(read):
            self._changed(*rows)

    async def unseen(self, viewer: Viewer) -> list[NoticeRow]:
        """Los avisos sin ver que ve, por su hora."""

        def read() -> list[NoticeRow]:
            with Session(get_engine()) as session:
                return _notice_rows(
                    session,
                    *viewer.where(NoticeRecord),
                    col(NoticeRecord.seen_at).is_(None),
                )

        return [row for row in await asyncio.to_thread(read) if viewer.sees(row)]

    async def to_speak(self, viewer: Viewer, client_id: str) -> list[NoticeRow]:
        """Los avisos sin ver que deben sonar ahora en ese aparato (`viewer`, el suyo), por su hora."""
        return [row for row in await self.unseen(viewer) if row.ring_client_id == client_id]

    async def notice(self, viewer: Viewer, notice_id: str) -> NoticeRow | None:
        """Un aviso que ve, visto o no."""

        def read() -> list[NoticeRow]:
            with Session(get_engine()) as session:
                return _notice_rows(session, NoticeRecord.id == notice_id)

        rows = await asyncio.to_thread(read)
        return rows[0] if rows and viewer.sees(rows[0]) else None

    async def said(self, notice_id: str) -> None:
        """El aviso de un encargo ya se dijo: deja de sonar, pero sigue sin ver hasta que lo atiendan."""

        def write() -> None:
            with Session(get_engine()) as session:
                write_lock(session)
                record = session.get(NoticeRecord, notice_id)
                if record is not None:
                    record.ring_until = _now()
                    session.commit()

        await asyncio.to_thread(write)

    async def mark_seen(
        self, viewer: Viewer, notice_id: str, *, user_id: str | None, client_id: str | None
    ) -> bool:
        """Atendido, para todos. False si no existe o no lo ve; repetirlo es True. Atender el que espera
        permiso sin continuar cierra esa ejecución."""
        loop = asyncio.get_running_loop()

        def write() -> bool:
            with Session(get_engine()) as session:
                write_lock(session)
                rows = _notice_rows(session, NoticeRecord.id == notice_id)
                if not rows or not viewer.sees(rows[0]):
                    return False
                record = session.get_one(NoticeRecord, notice_id)
                if record.seen_at is not None:
                    return True
                record.seen_at = _now()
                record.seen_by_user_id, record.seen_by_client_id = user_id, client_id
                closed = _give_up_waiting(session, record)
                session.commit()
            loop.call_soon_threadsafe(self._seen, rows[0])  # como en `create`
            if closed:
                loop.call_soon_threadsafe(self._changed, *closed)
            return True

        return await asyncio.to_thread(write)

    async def snooze(
        self, viewer: Viewer, notice_id: str, in_s: Any, *,
        user_id: str | None, client_id: str | None, request_key: str,
    ) -> tuple[AutomationRow, bool]:
        """Marca el aviso como visto y crea otra igual, de una sola vez, para dentro de `in_s`: todo o
        nada. De quién es no cambia; quien pospone es quien la crea. Como `create` con lo repetido."""
        timer = _parse({"kind": "timer", "in_s": in_s})
        loop = asyncio.get_running_loop()

        def write() -> tuple[AutomationRow, bool]:
            with Session(get_engine()) as session:
                write_lock(session)
                # Antes que nada: el reintento encuentra el aviso ya visto.
                known = _automation_rows(session, AutomationRecord.request_key == request_key)
                if known and viewer.sees(known[0]):
                    return known[0], False
                rows = _notice_rows(session, NoticeRecord.id == notice_id)
                if not rows or not viewer.sees(rows[0]):
                    raise AutomationError("notice_not_found")
                notice = session.get_one(NoticeRecord, notice_id)
                if notice.seen_at is not None:
                    raise AutomationError("notice_seen")
                notice.seen_at = _now()
                notice.seen_by_user_id, notice.seen_by_client_id = user_id, client_id
                closed = _give_up_waiting(session, notice)
                row = _insert(
                    # El de un encargo vuelve como recordatorio: posponer un aviso no lanza nada.
                    session, replace(
                        timer, kind="reminder" if notice.kind == "order" else notice.kind, text=notice.text
                    ),
                    home_id=notice.home_id, owner_user_id=notice.owner_user_id,
                    created_by_user_id=user_id, client_id=client_id,
                    conversation_id=notice.conversation_id, request_key=request_key,
                    agent=rows[0].agent,
                )
            loop.call_soon_threadsafe(self._seen, rows[0])
            loop.call_soon_threadsafe(self._changed, row, *closed)
            return row, True

        return await asyncio.to_thread(write)

    def _seen(self, row: NoticeRow) -> None:
        self._seen_ids.add(row.id)
        self._events.publish_seen_by(
            lambda client, _: Viewer.of(client).sees(row),
            lambda _: {"type": "notice_seen", "id": row.id},
        )

    def _changed(self, *rows: AutomationRow) -> None:
        self._wake.set()
        self._events.publish_seen_by(
            lambda client, _: any(Viewer.of(client).sees(row) for row in rows),
            lambda _: {"type": "automations_changed"},
        )

    # -- el reloj -----------------------------------------------------------------------

    async def run(self) -> None:
        """La arranca el lifespan y la cancela su `Teardown`."""
        while True:
            self._wake.clear()  # antes de leer: lo que cambie desde aquí vuelve a despertarlo
            try:
                delay = await self.tick()
            except Exception as e:  # noqa: BLE001 — frontera: tarea de fondo; se reintenta
                logger.warning("automations: el reloj falló (%s)", describe_error(e))
                delay = RETRY_S
            try:
                async with asyncio.timeout(delay):
                    await self._wake.wait()
            except TimeoutError:
                pass

    async def tick(self) -> float:
        """Dispara lo vencido y devuelve cuánto puede dormir. Una que falla no para a las demás."""
        now, failed = _now(), False
        for automation_id in await asyncio.to_thread(_due, now):
            self._seen_ids.clear()
            try:
                fired = await asyncio.to_thread(_fire, automation_id)
                if fired is not None:
                    await self.deliver(fired)
                    await self._audit_fired(fired.automation)
                    if fired.automation.kind == "order" and self.on_order is not None:
                        self.on_order()
            except Exception as e:  # noqa: BLE001 — frontera: se reintenta sin parar a las demás
                failed = True
                logger.warning(
                    "automations: no se pudo disparar id=%s (%s)", automation_id, describe_error(e)
                )
        if self._pruned_at is None or abs(now - self._pruned_at) >= PRUNE_EVERY:
            await asyncio.to_thread(_prune, now)
            self._pruned_at = now
        upcoming = await asyncio.to_thread(_next_after, now)
        limit = RETRY_S if failed else MAX_SLEEP_S
        if upcoming is None:
            return limit
        return min(limit, max(0.0, (upcoming - _now()).total_seconds()))

    async def deliver(self, fired: _Fired) -> None:
        """Publica lo que ya está guardado: el aviso, los que reemplaza y el cambio en la lista."""
        automation, notice = fired.automation, fired.notice
        for row in fired.replaced:
            self._seen(row)
        if notice is not None and notice.id in self._seen_ids:
            notice = None  # visto antes de repartirlo: su `notice_seen` ya salió
        if notice is not None:
            self._events.publish_seen_by(
                # Con los avisos apagados solo le llega el que suena en él: el temporizador que pidió.
                lambda client, config: Viewer.of(client).sees(notice)
                and (config.push_enabled or notice.ring_client_id == client.id),
                lambda client_id: {"type": "notice", "notice": view_notice(notice, client_id)},
            )
        self._changed(automation)
        if self.on_ring is not None and notice is not None and notice.ring_client_id is not None:
            self.on_ring(notice.ring_client_id)

    async def _audit_fired(self, automation: AutomationRow) -> None:
        logger.info("automations: disparada id=%s kind=%s", automation.id, automation.kind)
        # Lo que corre solo queda en la auditoría: ids, nunca el texto; de algo privado, ni de quién
        # ni cuál, que un admin la lee.
        private = automation.owner_user_id is not None
        await audit(
            Actor(
                "system", "owner", automation.home_id, None, None, frozenset(),
                "http", str(uuid4()),
            ),
            Decision("allow", None, "operate", FIRED_ACTION),
            resource_type="automation", resource_id=None if private else automation.id,
            conversation_id=None if private else automation.conversation_id,
        )


def _give_up_waiting(session: Session, notice: NoticeRecord) -> list[AutomationRow]:
    """Atender sin continuar el aviso que pide permiso cierra esa ejecución. Su encargo, si la había."""
    run = session.get(AutomationRunRecord, notice.run_id) if notice.run_id else None
    if notice.outcome != "waiting" or run is None or run.status != "waiting":
        return []
    run.status, run.error, run.ended_at = "failed", "dismissed", _now()
    session.flush()
    return _automation_rows(session, AutomationRecord.id == run.automation_id)


def _by_local_time(home_id: str) -> tuple[Any, ...]:
    return (
        AutomationRecord.home_id == home_id,
        col(AutomationRecord.status).in_(("active", "paused")),
        col(AutomationRecord.local_time).is_not(None),
    )


def move_to_timezone(session: Session, home: HomeRecord) -> None:
    """Recalcula las que van por hora local con la zona de `home`, en la transacción que la guarda.
    Lo ya vencido se deja al reloj; una hora única que quede en el pasado avisa ya."""
    zone, now = load_zone(home.timezone), _now()
    if zone is None:
        return
    where = (*_by_local_time(home.id), AutomationRecord.next_at > now)
    for record in session.exec(select(AutomationRecord).where(*where)).all():
        local = datetime.fromisoformat(record.local_time or "")
        record.next_at = next_occurrence(local, _days(record), zone, now)


def _due(now: datetime) -> list[str]:
    with Session(get_engine()) as session:
        return list(session.exec(
            select(AutomationRecord.id)
            .where(AutomationRecord.status == "active", AutomationRecord.next_at <= now)
            .order_by(col(AutomationRecord.next_at))
        ).all())


def _next_after(now: datetime) -> datetime | None:
    with Session(get_engine()) as session:
        return session.exec(
            select(AutomationRecord.next_at)
            .where(AutomationRecord.status == "active", AutomationRecord.next_at > now)
            .order_by(col(AutomationRecord.next_at))
            .limit(1)
        ).first()


def _fire(automation_id: str) -> _Fired | None:
    """El aviso y la próxima hora, en una transacción. None si ya no está activa o ya no toca."""
    with Session(get_engine()) as session:
        write_lock(session)
        now = _now()
        record = session.get(AutomationRecord, automation_id)
        if record is None or record.status != "active" or record.next_at > now:
            return None
        due = record.next_at
        repeats = bool(record.days) or record.every_h is not None
        if record.every_h is not None:
            step = timedelta(hours=record.every_h)
            due += (now - due) // step * step
            record.next_at = due + step
        elif record.days:
            home = session.get(HomeRecord, record.home_id)
            due, record.next_at = _advance(record, load_zone(home.timezone if home else None), now)
        else:
            record.status, record.ended_at = "ended", now
        if record.kind == "order":
            return _fire_order(session, record, due, record.next_at if repeats else now + ONCE_WAITS)
        timer = record.kind == "timer"
        notice_id = str(uuid4())
        session.execute(
            sqlite_insert(NoticeRecord).values(
                id=notice_id, home_id=record.home_id, owner_user_id=record.owner_user_id,
                conversation_id=record.conversation_id, automation_id=record.id,
                target_client_id=record.client_id if timer else None,
                kind=record.kind, text=record.text, due_at=due,
                ring_until=due + RING_FOR if timer else None, created_at=now,
            ).on_conflict_do_nothing(index_elements=["automation_id", "due_at"])
        )
        return _store_notice(session, record, notice_id, due, now)


def _store_notice(
    session: Session, record: AutomationRecord, notice_id: str, due: datetime, now: datetime
) -> _Fired:
    """Con el aviso ya añadido: retira los que reemplaza y los que no caben, guarda la transacción entera y
    lo devuelve listo para repartir."""
    # De una repetida solo queda el último: los que nadie vio no se acumulan.
    replaced = _notice_rows(
        session, NoticeRecord.automation_id == record.id, NoticeRecord.due_at < due,
        col(NoticeRecord.seen_at).is_(None),
    )
    for row in replaced:
        session.get_one(NoticeRecord, row.id).seen_at = now
    session.flush()
    unseen = (
        NoticeRecord.home_id == record.home_id,
        NoticeRecord.owner_user_id == record.owner_user_id,
        col(NoticeRecord.seen_at).is_(None),
    )
    session.execute(delete(NoticeRecord).where(col(NoticeRecord.id).in_(
        select(NoticeRecord.id).where(*unseen)
        .order_by(col(NoticeRecord.due_at).desc()).offset(MAX_UNSEEN).limit(-1)
    )))
    session.commit()
    notices = _notice_rows(session, NoticeRecord.id == notice_id)
    if record.owner_user_id is not None:  # de una persona desactivada: guardado, sin repartir
        owner = session.get(UserRecord, record.owner_user_id)
        if owner is None or not owner.is_active:
            notices = []
    return _Fired(
        _automation_rows(session, AutomationRecord.id == record.id)[0],
        notices[0] if notices else None,
        replaced,
    )


def _today(session: Session, home_id: str, now: datetime) -> datetime:
    """La medianoche del hogar (UTC si no tiene zona)."""
    home = session.get(HomeRecord, home_id)
    zone = load_zone(home.timezone if home else None) or UTC
    return now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def runs_today(session: Session, record: AutomationRecord, now: datetime) -> int:
    """Las ejecuciones de hoy de su persona; las que no llegaron a empezar no cuentan."""
    return session.exec(
        select(func.count()).select_from(AutomationRunRecord)
        .join(AutomationRecord, col(AutomationRecord.id) == AutomationRunRecord.automation_id)
        .where(
            AutomationRecord.owner_user_id == record.owner_user_id,
            AutomationRunRecord.created_at >= _today(session, record.home_id, now),
            func.coalesce(AutomationRunRecord.error, "") != "not_started",
        )
    ).one()


def _fire_order(session: Session, record: AutomationRecord, due: datetime, deadline: datetime) -> _Fired:
    """Deja una ejecución pendiente. Con otra sin acabar, esta vez no toca; sin cupo hoy, avisa una vez."""
    now, stale = _now(), live_run(session, record.id)
    if stale is not None and stale.status == "pending" and stale.deadline_at <= now:
        # No pudo lanzarse en todo su turno (OpenClaw caído): deja sitio a esta.
        stale.status, stale.error, stale.ended_at = "failed", "not_started", now
        session.flush()
    else:
        stale = None
    if live_run(session, record.id) is None:
        if runs_today(session, record, now) >= MAX_RUNS_DAY:
            said = session.exec(select(NoticeRecord.id).where(
                NoticeRecord.automation_id == record.id, NoticeRecord.outcome == "limit",
                NoticeRecord.created_at >= _today(session, record.home_id, now),
            )).first()
            if said is None:
                return order_notice(session, record, "limit", None)
            session.commit()
            return changed(session, record.id)
        session.add(AutomationRunRecord(
            automation_id=record.id, client_id=record.client_id, due_at=due, deadline_at=deadline,
            created_at=now,
        ))
    if stale is not None:
        return order_notice(session, record, "failed", stale)
    session.commit()
    return changed(session, record.id)


def changed(session: Session, automation_id: str) -> _Fired:
    """Ya guardado y sin aviso: solo cambia la lista."""
    return _Fired(_automation_rows(session, AutomationRecord.id == automation_id)[0], None, [])


def order_notice(
    session: Session, record: AutomationRecord, outcome: str, run: AutomationRunRecord | None,
    spoken: str | None = None,
) -> _Fired:
    """El aviso de un encargo, con la hora de ahora (una ejecución puede dejar dos: espera permiso y
    acaba), y guarda la transacción entera. Suena, si suena, lo mismo que un temporizador."""
    now, options, notice_id = _now(), order_options(record), str(uuid4())
    # Siempre después del anterior, aunque el reloj del sistema vuelva atrás: así lo reemplaza.
    last = session.exec(
        select(func.max(NoticeRecord.due_at)).where(NoticeRecord.automation_id == record.id)
    ).one()
    due = now if last is None or last < now else last + timedelta(microseconds=1)
    session.add(NoticeRecord(
        id=notice_id, home_id=record.home_id, owner_user_id=record.owner_user_id,
        conversation_id=run.conversation_id if run is not None else record.chat_id,
        automation_id=record.id, kind="order", text=record.name, due_at=due, ring_until=now + RING_FOR,
        created_at=now, run_id=run.id if run is not None else None, outcome=outcome,
        sticky=options["card"] == "sticky", voice=options["voice"], spoken=spoken,
    ))
    session.flush()
    return _store_notice(session, record, notice_id, due, now)


def _advance(
    record: AutomationRecord, zone: ZoneInfo | None, now: datetime
) -> tuple[datetime, datetime]:
    """(la última hora ya pasada, la próxima) de una repetida: de las perdidas, solo avisa la última."""
    due, days = record.next_at, _days(record)
    local = datetime.fromisoformat(record.local_time or "")
    if zone is None:  # ya no se carga: con el desfase que tenía, hasta que vuelva
        zone = cast(ZoneInfo, _last_offset(due, local, days))
    # Una semana atrás ya cae la última perdida: no hace falta recorrerlas todas.
    after = max(due, now - timedelta(days=8))
    while (upcoming := next_occurrence(local, days, zone, after)) <= now:
        due = after = upcoming
    return due, upcoming


def _last_offset(due: datetime, local: datetime, days: tuple[str, ...]) -> timezone:
    """El desfase con el que `due` cae a la hora de `local` en uno de sus días."""
    # shortcut: con dos días seguidos en UTC-10 o desde UTC+13 puede errar un día; si alguna vez falta
    # una zona guardada en serio, guardar el desfase en la fila.
    utc = due.replace(tzinfo=None)
    for shift in (0, 1, -1):
        wall = datetime.combine(utc.date() + timedelta(days=shift), local.time())
        if timedelta(hours=-12) <= wall - utc <= timedelta(hours=14) and DAYS[wall.weekday()] in days:
            return timezone(wall - utc)
    return UTC


def _prune(now: datetime) -> None:
    cut = now - KEEP
    with Session(get_engine()) as session:
        session.execute(delete(NoticeRecord).where(or_(
            col(NoticeRecord.seen_at) < cut,
            col(NoticeRecord.seen_at).is_(None) & (col(NoticeRecord.created_at) < cut),
        )))
        session.execute(delete(AutomationRecord).where(
            col(AutomationRecord.status) != "active", col(AutomationRecord.ended_at) < cut
        ))
        session.execute(delete(AutomationRunRecord).where(col(AutomationRunRecord.ended_at) < cut))
        session.commit()
