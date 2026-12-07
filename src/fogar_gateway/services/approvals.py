"""Aprobaciones en el chat (pieza 2 de la UI del chat, 2026-12-07): puente de las de OpenClaw.

Una aprobación **solo la crea código**, nunca el agente: aquí, OpenClaw cuando un comando
(`exec.approval.requested`) o un plugin (`plugin.approval.requested`) la pide. El gateway:

- se queda solo con las de sesiones que son conversaciones de Fogar (`ConversationIndex`); el
  resto no existe para los aparatos;
- les pone **su** id (el de OpenClaw nunca sale) y las reparte por el canal de la conversación
  (`approval_requested`: llega por `/ws/stream` y por `/events` a quien la tiene abierta) o se
  recogen al abrirla (`pending_for`);
- al contestar (`resolve`, desde `POST /approvals/{id}`, que ya decidió con `authorize` si quien
  contesta puede) llama a `exec.approval.resolve` / `plugin.approval.resolve` (`allow-once` o
  `deny`); la primera respuesta gana, también si se contesta desde OpenClaw
  (`*.approval.resolved`): en los dos casos sale `approval_resolved` y desaparece;
- caduca cuando dice OpenClaw (`expiresAtMs`), sin plazo propio.

Lo que se enseña (comando, título, descripción) es de OpenClaw y se limpia (`clean_display`) y
se corta. Vive en memoria: tras reiniciar o reconectar, `backfill` vuelve a pedir las pendientes
(`exec.approval.list`, `plugin.approval.list`), como recomienda OpenClaw. Ni comandos ni títulos van
a los logs: ids, tipo y resultado.
"""

import asyncio
import logging
import re
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from fogar_gateway.services.openclaw.failures import ORCHESTRATOR_ERROR
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.text import clean_display

logger = logging.getLogger(__name__)

Kind = Literal["exec", "plugin"]
Answer = Literal["approve", "deny"]
Risk = Literal["normal", "high"]

KINDS: dict[str, Kind] = {
    "exec.approval.requested": "exec", "plugin.approval.requested": "plugin",
}
RESOLVED_EVENTS = frozenset({"exec.approval.resolved", "plugin.approval.resolved"})
EVENTS = frozenset(KINDS) | RESOLVED_EVENTS
RESOLVE_METHOD: dict[Kind, str] = {"exec": "exec.approval.resolve", "plugin": "plugin.approval.resolve"}
LIST_METHOD: dict[Kind, str] = {"exec": "exec.approval.list", "plugin": "plugin.approval.list"}
_TO_OPENCLAW: dict[Answer, str] = {"approve": "allow-once", "deny": "deny"}
_FROM_OPENCLAW = {"allow-once": "approved", "allow-always": "approved", "deny": "denied"}
# Las severidades de un plugin en OpenClaw: `info`, `warning` (la de por defecto) y `critical`. Falla
# cerrado: solo `info` y `warning` dejan la aprobación en `operate`; cualquier otra (o ninguna) es de
# riesgo alto (Sito, 2026-12-07).
_LOW_SEVERITY = frozenset({"info", "warning"})
_BLANKS = re.compile(r"\s+")

TITLE_MAX = 120
SUMMARY_MAX = 500
MAX_PENDING = 64  # por gateway: lo que pase de aquí se queda en OpenClaw (su Control UI)
MAX_PER_CONVERSATION = 8  # una conversación no agota los huecos de las demás
MAX_EXPIRY_S = 24 * 3600  # una caducidad más lejana no es de OpenClaw: se descarta
_RECENT = 256  # ids ya resueltos que se recuerdan para contestar 409 y no 404
REQUEST_TIMEOUT_S = 10.0


class _Index(Protocol):
    def get(self, session_key: str) -> Conversation | None: ...


class _Channel(Protocol):
    def publish_approval(self, payload: dict) -> None: ...


class _Channels(Protocol):
    def get(self, session_key: str) -> Any: ...


Request = Callable[[str, dict, float], Awaitable[dict]]


class ApprovalError(Exception):
    """Una respuesta que no se aplica: `code` va a la API tal cual (`already_resolved`,
    `orchestrator_unavailable`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(eq=False)
class Approval:
    id: str  # el del gateway: lo único que ven los aparatos
    kind: Kind
    source_id: str = field(repr=False)  # el de OpenClaw
    conversation: Conversation
    title: str
    summary: str
    risk: Risk
    expires_at_ms: int
    answering: bool = False
    # Lo que llegó mientras se contestaba (caducidad o respuesta desde OpenClaw): se aplica si la
    # respuesta del gateway no llega a OpenClaw.
    deferred: str | None = None
    _timer: asyncio.TimerHandle | None = field(default=None, repr=False)

    @property
    def level(self) -> str:
        """El nivel de `authorize` de quien contesta: `sensitive` (admin u owner) si es de riesgo
        alto (`parse`), si no `operate` (la persona de la conversación)."""
        return "sensitive" if self.risk == "high" else "operate"

    def requested(self) -> dict[str, Any]:
        return {
            "type": "approval_requested",
            "id": self.id,
            "conversation": self.conversation.id,
            "kind": self.kind,
            "title": self.title,
            "summary": self.summary,
            "risk": self.risk,
            "expires_at": datetime.fromtimestamp(self.expires_at_ms / 1000, UTC).isoformat(),
        }


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def parse(kind: Kind, payload: dict) -> dict[str, Any] | None:
    """Lo que el gateway usa de un `*.approval.requested` (forma de OpenClaw 2026.12.1), ya
    limpio; None si no tiene la forma esperada."""
    source_id = _str(payload.get("id"))
    request = payload.get("request")
    expires = payload.get("expiresAtMs")
    if (
        source_id is None or not isinstance(request, dict)
        or not isinstance(expires, int) or isinstance(expires, bool)
    ):
        return None
    session_key = _str(request.get("sessionKey"))
    if session_key is None:
        return None
    if kind == "exec":
        command = _str(request.get("command"))
        if command is None:
            return None
        title = "Ejecutar un comando"
        # En una línea y sin blancos repetidos: que saltos o espacios no escondan el resto.
        full = _BLANKS.sub(" ", clean_display(command, len(command) + 1))
        summary = clean_display(full, SUMMARY_MAX)
        # Un comando en la máquina de OpenClaw siempre es de riesgo alto: lo aprueba un admin u owner
        # (Sito, 2026-12-07). `warningText` no sirve de señal: son avisos de la ejecución.
        risk: Risk = "high"
    else:
        plugin_title = _str(request.get("title"))
        if plugin_title is None:
            return None
        title = clean_display(plugin_title, TITLE_MAX)
        summary = clean_display(_str(request.get("description")) or "", SUMMARY_MAX, one_line=False)
        severity = request.get("severity")
        risk = "normal" if isinstance(severity, str) and severity.lower() in _LOW_SEVERITY else "high"
    return {
        "source_id": source_id, "session_key": session_key.lower(), "title": title,
        "summary": summary, "risk": risk, "expires_at_ms": expires,
    }


class Approvals:
    def __init__(
        self,
        index: _Index,
        channels: _Channels,
        request: Request,
        *,
        now_ms: Callable[[], int] = lambda: int(datetime.now(UTC).timestamp() * 1000),
    ) -> None:
        self._index = index
        self._channels = channels
        self._request = request
        self._now_ms = now_ms
        self._by_id: dict[str, Approval] = {}
        self._by_source: dict[tuple[Kind, str], Approval] = {}
        self._resolved: OrderedDict[str, Conversation] = OrderedDict()

    # --- de OpenClaw ------------------------------------------------------------------------

    def on_event(self, event: str, payload: dict) -> None:
        """Del dispatcher (síncrono: no espera nada). Nunca lanza."""
        try:
            kind = KINDS.get(event)
            if kind is not None:
                self._requested(kind, payload)
            elif event in RESOLVED_EVENTS:
                self._remote_resolved("exec" if event.startswith("exec.") else "plugin", payload)
        except Exception as e:  # noqa: BLE001 — frontera con OpenClaw: un evento raro no rompe nada
            logger.warning("approvals: evento %s descartado (%s)", event, describe_error(e))

    def _requested(self, kind: Kind, payload: dict) -> None:
        fields = parse(kind, payload)
        if fields is None:
            logger.info("approvals: %s.approval.requested con forma inesperada: descartada", kind)
            return
        if (kind, fields["source_id"]) in self._by_source:
            return  # repetida (la recuperación y el evento en vivo se cruzan)
        conversation = self._index.get(fields["session_key"])
        if conversation is None:
            logger.debug("approvals: %s de una sesión que no es de Fogar: ignorada", kind)
            return
        delay_s = (fields["expires_at_ms"] - self._now_ms()) / 1000
        if delay_s <= 0 or delay_s > MAX_EXPIRY_S:
            return
        if (
            len(self._by_id) >= MAX_PENDING
            or len(self.pending_for(conversation.id)) >= MAX_PER_CONVERSATION
        ):
            logger.warning("approvals: demasiadas pendientes: la nueva solo se ve en OpenClaw")
            return
        approval = Approval(
            id=uuid.uuid4().hex, kind=kind, source_id=fields["source_id"],
            conversation=conversation, title=fields["title"], summary=fields["summary"],
            risk=fields["risk"], expires_at_ms=fields["expires_at_ms"],
        )
        approval._timer = asyncio.get_running_loop().call_later(delay_s, self._expire, approval)
        self._by_id[approval.id] = approval
        self._by_source[(kind, approval.source_id)] = approval
        logger.info(
            "approvals: pedida id=%s kind=%s conversation=%s risk=%s",
            approval.id, kind, conversation.id, approval.risk,
        )
        self._publish(approval, approval.requested())

    def _remote_resolved(self, kind: Kind, payload: dict) -> None:
        source_id = _str(payload.get("id"))
        approval = self._by_source.get((kind, source_id)) if source_id is not None else None
        if approval is None:
            return  # no es nuestra
        decision = _FROM_OPENCLAW.get(payload.get("decision"), "resolved")  # type: ignore[arg-type]
        if approval.answering:
            approval.deferred = decision  # si la respuesta del gateway falla, ganó esta
            return
        self._finish(approval, decision, None)

    async def backfill(self) -> None:
        """Las pendientes de antes de conectar (al arrancar y al reconectar). Con la lista de un
        tipo en la mano, las de ese tipo que ya no están en OpenClaw se cierran (su `*.resolved`
        se perdió en el corte)."""
        for kind, method in LIST_METHOD.items():
            try:
                result = await self._request(method, {}, REQUEST_TIMEOUT_S)
            except Exception as e:  # noqa: BLE001 — frontera: sin lista, las que lleguen en vivo
                logger.info("approvals: %s no disponible (%s)", method, describe_error(e))
                continue
            items = result.get("approvals") if isinstance(result, dict) else result
            if not isinstance(items, list):
                continue
            live = {i.get("id") for i in items if isinstance(i, dict)}
            for (k, source_id), approval in list(self._by_source.items()):
                if k == kind and source_id not in live and not approval.answering:
                    self._finish(approval, "resolved", None)
            for item in items:
                if isinstance(item, dict):
                    self._requested(kind, item)

    # --- de los aparatos ------------------------------------------------------------------

    def get(self, approval_id: str) -> Approval | None:
        return self._by_id.get(approval_id)

    def recently_resolved(self, approval_id: str) -> Conversation | None:
        """La conversación de una ya cerrada hace poco (para un 409 en vez de un 404)."""
        return self._resolved.get(approval_id)

    def pending_for(self, conversation_id: str) -> list[Approval]:
        return [a for a in self._by_id.values() if a.conversation.id == conversation_id]

    def waiting(self, session_key: str) -> bool:
        """Hay una pendiente en esa conversación: su turno no caduca (`ChannelHub.approval_waiting`)."""
        return any(a.conversation.session_key == session_key for a in self._by_id.values())

    async def resolve(self, approval: Approval, answer: Answer, by: str | None) -> str:
        """Contesta en OpenClaw y cierra la aprobación para todos. Quien llama ya comprobó los
        permisos. `ApprovalError`: `already_resolved` (otra respuesta, OpenClaw o la caducidad ganó)
        u `orchestrator_unavailable` (no se pudo contestar: sigue pendiente)."""
        if approval.answering or self._by_id.get(approval.id) is not approval:
            raise ApprovalError("already_resolved")
        approval.answering = True
        try:
            await self._request(
                RESOLVE_METHOD[approval.kind],
                {"id": approval.source_id, "decision": _TO_OPENCLAW[answer]},
                REQUEST_TIMEOUT_S,
            )
        except asyncio.CancelledError:
            # Sin saber si llegó: sigue pendiente (o se aplica lo que llegase mientras tanto).
            approval.answering = False
            if approval.deferred is not None:
                self._finish(approval, approval.deferred, None)
            raise
        except Exception as e:  # noqa: BLE001 — frontera con OpenClaw
            # Rechazada: solo se da por cerrada si OpenClaw ya no la tiene pendiente.
            gone = _rejected(e) and not await self._still_pending(approval)
            approval.answering = False
            if approval.deferred is not None or gone:
                self._finish(approval, approval.deferred or "resolved", None)
                raise ApprovalError("already_resolved") from None
            logger.warning("approvals: no se pudo contestar id=%s (%s)", approval.id, describe_error(e))
            raise ApprovalError("orchestrator_unavailable") from None
        decision = "approved" if answer == "approve" else "denied"
        self._finish(approval, decision, by)
        return decision

    # --- interno ----------------------------------------------------------------------------

    def _expire(self, approval: Approval) -> None:
        if approval.answering:
            approval.deferred = "expired"  # si la respuesta llega a OpenClaw, gana ella
            return
        self._finish(approval, "expired", None)

    async def _still_pending(self, approval: Approval) -> bool:
        """Si OpenClaw la sigue teniendo pendiente (ante la duda, sí: no se cierra a ciegas)."""
        try:
            result = await self._request(LIST_METHOD[approval.kind], {}, REQUEST_TIMEOUT_S)
        except Exception:  # noqa: BLE001 — frontera con OpenClaw
            return True
        items = result.get("approvals") if isinstance(result, dict) else result
        if not isinstance(items, list):
            return True
        return any(isinstance(i, dict) and i.get("id") == approval.source_id for i in items)

    def _finish(self, approval: Approval, decision: str, by: str | None) -> None:
        if self._by_id.pop(approval.id, None) is None:
            return
        self._by_source.pop((approval.kind, approval.source_id), None)
        if approval._timer is not None:
            approval._timer.cancel()
        self._resolved[approval.id] = approval.conversation
        while len(self._resolved) > _RECENT:
            self._resolved.popitem(last=False)
        logger.info("approvals: cerrada id=%s decision=%s", approval.id, decision)
        self._publish(approval, {
            "type": "approval_resolved",
            "id": approval.id,
            "conversation": approval.conversation.id,
            "decision": decision,
            "by": by,
        })

    def _publish(self, approval: Approval, payload: dict) -> None:
        channel = self._channels.get(approval.conversation.session_key)
        if channel is not None:
            channel.publish_approval(payload)


def _rejected(error: Exception) -> bool:
    """OpenClaw rechazó la respuesta (`orchestrator_error`, no una caída): puede que ya no esté
    pendiente («unknown or expired approval id») o que no acepte la decisión."""
    return isinstance(error, OrchestratorRequestError) and str(error) == ORCHESTRATOR_ERROR
