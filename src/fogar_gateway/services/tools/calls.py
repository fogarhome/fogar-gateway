"""Tool calls (#480): from the plugin to the device (or the gateway itself) and back.

`ToolCalls.handle` receives a call from the OpenClaw plugin, resolves its conversation
(`ConversationIndex`) and the turn's `Actor` (whoever speaks, not the device that serves the tool),
checks permissions (`policy.decide`: resource rules and `authorize`, the agent's `operate`
ceiling), validates the arguments, picks the device (in its reconnection grace it waits up to
`GRACE_WAIT_S` for it to come back), revalidates that it is still active and has `tools:provide`,
applies the `MAX_IN_FLIGHT` cap per device, sends it a live `tool_call` event over its `/events`
(no id, no buffer: never replayed on reconnect) and waits for its answer (`resolve`, from
`POST /tools/calls/{call_id}`) up to the tool's `timeout_s`.

A tool the gateway serves itself (`GatewayTool`) takes the same permission and argument checks,
then runs its handler in this process (capped by `MAX_GATEWAY_IN_FLIGHT`, no device involved).
The plugin also asks `check` before a gateway tool that has one: does this call need an approval?
Executing such a tool looks for a grant (`take_grant`) and tells the handler who approved, if anyone.

Every call is recorded exactly once (`store.record_call`, the unified audit trail, the `tools`
counter of `gateway_stats` and an INFO line) with its `outcome` and `ms`. Arguments, results and
profile labels never go to a log: DEBUG only gets lengths.
"""

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple, Protocol

from fogar_gateway.core.exceptions import ClientInactive, ClientNotFound
from fogar_gateway.models.schemas import Client
from fogar_gateway.services.audit import audit
from fogar_gateway.services.authz import Actor, Decision
from fogar_gateway.services.authz.model import SpeakerRole
from fogar_gateway.services.authz.registry import TOOLS_CALL
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.ha.rules import DENY_ALL, HouseRules
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import MEMBER, TOOLS_PROVIDE
from fogar_gateway.services.stats import gateway_stats
from fogar_gateway.services.text import clean_display
from fogar_gateway.services.tools import store
from fogar_gateway.services.tools.catalog import (
    MAX_CHECK_DESCRIPTION,
    MAX_CHECK_TITLE,
    TOOL_NAME,
    CheckResult,
    GatewayCall,
    GatewayProvider,
    Provider,
    ToolCatalog,
    ToolSpec,
    validate_args,
)
from fogar_gateway.services.tools.policy import audience_for, audience_role, decide, guest_refused

logger = logging.getLogger(__name__)

MAX_IN_FLIGHT = 8  # per device
MAX_GATEWAY_IN_FLIGHT = 16  # gateway tool handlers running at once, all tools together
CHECK_TIMEOUT_S = 8.0  # the plugin gives up on a check after 10 s
VERDICT_TTL_S = 180.0  # a check verdict outlives a 120 s approval with slack, then it is gone
MAX_VERDICTS = 256  # verdicts waiting for their execution (oldest dropped first)
GRACE_WAIT_S = 3.0  # lo que espera una llamada a un aparato en su gracia de reconexión
MAX_RESULT_BYTES = 64 * 1024
_GRACE_POLL_S = 0.25  # respaldo si nadie avisa de un cambio del catálogo
_ERROR_CODE = re.compile(r"[a-z_]{1,64}")
_CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")  # el `callId` del plugin que vale para logs y auditoría

OK = "ok"
NOT_ALLOWED = "not_allowed"
DEVICE_OFFLINE = "device_offline"
TIMEOUT = "timeout"
INVALID_ARGS = "invalid_args"
DEVICE_ERROR = "device_error"
DEVICE_BUSY = "device_busy"
ORCHESTRATOR_DISCONNECTED = "orchestrator_disconnected"
RESULT_TOO_LARGE = "result_too_large"
# A `sensitive` call from the agent with no approval in Fogar behind it (old plugin, skipped hook).
NOT_APPROVED = "not_approved"


class _LiveDevice(Protocol):
    def publish_live(self, data: dict) -> None: ...


class _Events(Protocol):
    def device(self, client_id: str) -> _LiveDevice | None: ...


class _Conversations(Protocol):
    def get(self, session_key: str) -> Conversation | None: ...


class _Turn(Protocol):
    id: str
    ended: bool
    by_client_id: str | None  # el aparato que lo originó; None en un push
    by_name: str | None  # su nombre (lo que ve quien aprueba), nunca a un log
    run_id: str | None  # el run de OpenClaw del turno, cuando ya se conoce
    joined: set[str]  # los aparatos de otros mensajes que OpenClaw puede haber sumado a su run
    speaker_role: SpeakerRole | None  # quién habla en él según el aparato (el más restringido)


class _Run(Protocol):
    """Who sent a run of the conversation (`channel.RunOrigin`, read-only)."""

    @property
    def by_client_id(self) -> str: ...
    @property
    def by_name(self) -> str: ...
    @property
    def speaker_role(self) -> SpeakerRole | None: ...
    @property
    def joined(self) -> frozenset[str]: ...


class _Who(NamedTuple):
    """Who is behind an agent's call (`ToolCalls._who`): ids and roles; `name` only for whoever approves."""

    origin: str | None  # the device that sent its turn or run
    joined: frozenset[str]
    speaker: SpeakerRole | None
    trace: str
    name: str | None
    # Whose role limits what the agent may do (`store.speaker_actions`): `origin` and `joined`, or with
    # no open turn its run's devices (never its identity: only a guest's run counts for that).
    acting: tuple[str | None, frozenset[str]] = (None, frozenset())


# Without a conversation or a resolved tool there is no level: it is recorded as the highest (fails closed).
_UNRESOLVED = Decision("deny", "not_visible", "manage", TOOLS_CALL["manage"].id)


@dataclass
class PluginCall:
    call_id: str  # el del plugin; el aparato ve otro, del gateway
    tool: str
    args: object  # lo que mandó el agente; `validate_args` rechaza lo que no sea un objeto
    session_key: str | None
    agent_id: str | None
    run_id: str | None
    # The agent's own tool call id (OpenClaw's): what a plugin approval guards.
    tool_call_id: str | None = None

    # Lo que va a un log, al registro o a la auditoría: `tool` y `callId` vienen del plugin y
    # son texto libre; lo que no encaja en su forma se apunta como `?` (nunca el valor).
    @property
    def tool_label(self) -> str:
        return self.tool if TOOL_NAME.fullmatch(self.tool) else "?"

    @property
    def call_label(self) -> str:
        return self.call_id if _CALL_ID.fullmatch(self.call_id) else "?"


@dataclass
class CallResult:
    """Cómo acabó una llamada.

    `ok=True` lleva `result`. Si no, `error` es uno de los códigos estables (`not_allowed`,
    `device_offline`, `timeout`, `invalid_args`, `device_error`, `device_busy` o, solo en el
    registro, `orchestrator_disconnected`). Un error del aparato es siempre
    `error="device_error"` con su código en `code` cuando cumple `[a-z_]{1,64}` (o
    `result_too_large` si su resultado pasa de 64 KiB); `code=None` si no trae uno válido.
    """

    ok: bool
    result: object | None = None
    error: str | None = None
    code: str | None = None

    @property
    def outcome(self) -> str:
        return OK if self.ok else (self.error or DEVICE_ERROR)

    def to_plugin(self) -> dict:
        if self.ok:
            return {"ok": True, "result": self.result}
        out: dict[str, Any] = {"ok": False, "error": self.error}
        if self.code is not None:
            out["code"] = self.code
        return out


class ToolFailure(Exception):
    """A gateway tool handler's way to refuse or fail with a stable code (`[a-z_]{1,64}`, never
    free text or details): `not_approved` is the `NOT_APPROVED` outcome (an approval was needed and
    there is none); any other code is a `device_error` carrying it, as a device's error does."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code

    def result(self) -> CallResult:
        if self.code == NOT_APPROVED:
            return CallResult(False, error=NOT_APPROVED)
        code = self.code if _ERROR_CODE.fullmatch(self.code) else None
        return CallResult(False, error=DEVICE_ERROR, code=code)


@dataclass
class _Pending:
    provider_id: str
    future: asyncio.Future[CallResult] = field(repr=False)


def _result_size(value: object) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _args_digest(args: object) -> str | None:
    """sha256 of the canonical JSON of a call's arguments (key order and spacing do not count);
    None if they cannot be serialised (then no verdict is kept)."""
    try:
        canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError, RecursionError):
        return None
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _ok_result(value: object) -> CallResult:
    """A success carrying `value`, or `result_too_large` (also when it cannot be measured)."""
    try:
        size = _result_size(value)
    except (TypeError, ValueError, RecursionError):
        size = MAX_RESULT_BYTES + 1
    if size > MAX_RESULT_BYTES:
        return CallResult(False, error=DEVICE_ERROR, code=RESULT_TOO_LARGE)
    logger.debug("tools: resultado result_len=%d", size)
    return CallResult(True, result=value)


_ORIGIN_NAME_MAX = 40


def with_origin(result: CheckResult, by_name: str | None, speaker: SpeakerRole | None) -> CheckResult:
    """An approval says where it was asked from: the device that opened the turn, if a guest
    spoke on it, or that no device was behind it (a task, a push). First in the description, so the
    plugin's cut never takes it; a guest also in the title. Anything else, as it is."""
    if result.decision != "approval":
        return result
    name = clean_display(by_name, _ORIGIN_NAME_MAX) if by_name else ""
    guest = speaker == "guest"
    where = f"Desde «{name}»" + (", un invitado" if guest else "") if name else (
        "Desde un aparato, un invitado" if guest else "Sin aparato detrás (una tarea o un aviso)"
    )
    title = result.title or ""
    return replace(
        result,
        title=clean_display(f"Invitado · {title}", MAX_CHECK_TITLE) if guest else result.title,
        description=clean_display(f"{where} · {result.description or ''}", MAX_CHECK_DESCRIPTION),
    )


def _allowed(d: Decision, approved: bool) -> bool:
    """`approved`: a person already approved this very call, which is the confirmation a sensitive
    act asks for (`confirm` counts as allowed, as in `POST /approvals/{id}`)."""
    if approved and d.level != "sensitive":
        return False  # the approval was for a sensitive act; a tool that changed level is not
    return d.effect == "allow" or (approved and d.effect == "confirm")


class ToolCalls:
    def __init__(
        self,
        catalog: ToolCatalog,
        events_hub: _Events,
        conversations: _Conversations,
        *,
        clock: Callable[[], float] = time.monotonic,
        turn_of: Callable[[str], _Turn | None] = lambda _: None,
        run_of: Callable[[str, str | None], _Run | None] = lambda *_: None,
        take_grant: Callable[[str | None, str | None, str | None], Awaitable[Actor | None]] | None = None,
    ) -> None:
        self._catalog = catalog
        self._events = events_hub
        self._conversations = conversations
        self._clock = clock
        # El turno abierto de una conversación (su `ChannelTurn`); sin él, el actor es `unknown`.
        self._turn_of = turn_of
        # Quién mandó un run de la conversación cuyo turno no es el abierto (espera tras un push,
        # se cortó): una llamada de un run de invitado sigue siendo de un invitado.
        self._run_of = run_of
        # Who approved a `sensitive` tool call (`Approvals.take_grant`, one use); None without one.
        self._take_grant = take_grant
        self._pending: dict[str, _Pending] = {}
        self._in_flight: dict[str, int] = {}
        self._gateway_in_flight = 0  # handlers and checks of gateway tools, together
        # (session_key, tool_call_id, tool) → ("allow" | "approval", args digest, subject, expiry): what
        # `check` said about these very arguments, for the execution of that call to find. One use;
        # bounded; expires.
        self._verdicts: dict[tuple[str, str, str], tuple[str, str, str | None, float]] = {}
        self._changed = asyncio.Event()
        # `fail_all` la sube: una llamada aún sin mandar que la ve cambiar se cierra igual.
        self._generation = 0
        self._fail_outcome = ORCHESTRATOR_DISCONNECTED

    # --- avisos --------------------------------------------------------------------------

    def catalog_changed(self) -> None:
        """El catálogo cambió (se encadena desde `ToolCatalog.on_change`): despierta a las
        llamadas que esperan en la gracia a que su aparato vuelva."""
        event, self._changed = self._changed, asyncio.Event()
        event.set()

    # --- la llamada ----------------------------------------------------------------------

    async def handle(self, call: PluginCall) -> CallResult:
        started = self._clock()
        conversation = (
            self._conversations.get(call.session_key) if call.session_key is not None else None
        )
        actor = await self._actor(call, conversation)
        # A `sensitive` tool runs only as whoever approved that very call in Fogar (or in OpenClaw,
        # as the machine); the device still gets the conversation's audience (Sito, 2026-12-07).
        approver = None
        # A tool with `check` (gateway tools only) also looks for a grant: its handler decides what
        # an approval was needed for.
        found = self._catalog.provider_of(call.tool, self._clock())
        if (
            found is not None and (found[1].level == "sensitive" or found[1].check)
            and self._take_grant is not None
        ):
            approver = await self._take_grant(call.session_key, call.tool_call_id, call.tool)
            if approver is not None:
                try:  # con lo que puede ahora, no con lo que podía al aprobar
                    approver = await asyncio.to_thread(store.actor_now, approver)
                except Exception as e:  # noqa: BLE001 — frontera con la BD: sin saber quién es hoy, no vale
                    logger.warning("tools: quien aprobó no disponible: %s", describe_error(e))
                    approver = None
        try:
            result, provider, decision = await self._run(
                call, conversation, approver or actor, audience_actor=actor,
                approved=approver is not None,
            )
        except asyncio.CancelledError:
            # Cancelada desde fuera: `_run` ya limpió; no se registra ni se traga.
            logger.debug("tools: llamada cancelada tool=%s", call.tool_label)
            raise
        if (
            not result.ok and result.error == NOT_ALLOWED
            and decision.reason == "agent_ceiling" and decision.level == "sensitive"
        ):
            result = CallResult(False, error=NOT_APPROVED)
        ms = int((self._clock() - started) * 1000)
        await self._record(
            call, conversation, provider, approver or actor, decision, result.outcome, ms,
        )
        return result

    async def _actor(
        self, call: PluginCall, conversation: Conversation | None, who: _Who | None = None
    ) -> Actor:
        """Quien habla en el turno (ADR §2.2), no el aparato que da la herramienta: en una
        conversación del hogar, `unknown` (member); en una privada con un turno abierto por un
        aparato, su dueño con el rol de AHORA y los scopes del aparato que originó el turno. Sin
        turno (una tarea programada, un push) o si algo falla, `unknown`: nunca más privilegio. Con un
        rol propio, además, solo lo que ese rol permite, también en una conversación del hogar; sin
        persona detrás, lo que el hogar deja al rol Miembro; con otros mensajes sumados al turno
        (`joined`), lo que puedan todos a la vez (`store.speaker_actions`). `who`: ya leído (`_who`)."""
        home = conversation.home_id if conversation is not None else None
        origin, joined, speaker, trace, _, acting = who or self._who(call, conversation)
        by, by_joined = acting
        actions: frozenset[str] | None = None
        rules: HouseRules | None = DENY_ALL
        if conversation is not None:
            try:
                actions = await asyncio.to_thread(
                    store.speaker_actions, conversation.home_id, conversation.owner_user_id, by, by_joined
                )
                rules = await asyncio.to_thread(
                    store.speaker_rules, conversation.home_id, conversation.owner_user_id
                )
            except Exception as e:  # noqa: BLE001 — frontera con la BD: sin saber su rol o sus reglas, no puede nada
                logger.warning("tools: rol del turno no disponible: %s", describe_error(e))
                actions = frozenset()
        unknown = Actor(
            "unknown", MEMBER, home, None, origin, frozenset(), "agent", trace[:128],
            call.agent_id, call.run_id, actions=actions, rules=rules, speaker=speaker, joined=joined,
        )
        if conversation is None or origin is None or conversation.owner_user_id is None:
            return unknown
        try:
            identity = await asyncio.to_thread(
                store.turn_identity, conversation.home_id, conversation.owner_user_id, origin
            )
        except Exception as e:  # noqa: BLE001 — frontera con la BD: sin identidad, `unknown`
            logger.warning("tools: identidad del turno no disponible: %s", describe_error(e))
            return unknown
        if identity is None:  # su dueño ya no está activo
            return unknown
        role, scopes = identity
        return Actor(
            "person", role, home, conversation.owner_user_id, origin, scopes, "agent", trace[:128],
            call.agent_id, call.run_id, actions=actions, rules=rules, speaker=speaker, joined=joined,
        )

    def _live_turn(self, call: PluginCall, conversation: Conversation | None) -> _Turn | None:
        """The open turn this call belongs to; None if there is none or it is not this call's."""
        turn: _Turn | None = None
        try:
            if call.session_key is not None and conversation is not None:
                turn = self._turn_of(call.session_key)
        except Exception as e:  # noqa: BLE001 — frontera: sin turno, `unknown`
            logger.warning("tools: turno no disponible: %s", describe_error(e))
        # Una llamada de otro run que el del turno abierto (una tarea programada que coincide con
        # un turno de su dueño) no es de ese turno: sin turno, `unknown`.
        other_run = turn is not None and turn.run_id and call.run_id and turn.run_id != call.run_id
        return turn if turn is not None and not turn.ended and not other_run else None

    def _own_run(self, call: PluginCall, conversation: Conversation | None) -> _Run | None:
        """With no open turn of its own (its run waits behind a push, or its turn was cut while the
        run goes on), the conversation's run of a call, or with no `runId` a guest's unfinished run.
        Only a guest's counts for the actor (`_who`); any other, as before: nobody behind it."""
        if call.session_key is None or conversation is None:
            return None
        try:
            run = self._run_of(call.session_key, call.run_id)
        except Exception as e:  # noqa: BLE001 — frontera: sin saberlo, como sin turno
            logger.warning("tools: run no disponible: %s", describe_error(e))
            return None
        return run

    def _who(self, call: PluginCall, conversation: Conversation | None) -> _Who:
        """Who is behind a call, read once: its open turn, or with none its run (`_own_run`), which
        counts as who speaks only if a guest's; any run's devices still limit what the agent may do
        (`acting`). The name (for whoever approves) is its turn's or its run's device."""
        turn = self._live_turn(call, conversation)
        if turn is not None:
            joined = frozenset(turn.joined)
            acting = (turn.by_client_id, joined)
            return _Who(turn.by_client_id, joined, turn.speaker_role, turn.id, turn.by_name, acting)
        run = self._own_run(call, conversation)
        name = run.by_name if run is not None else None
        if run is None:
            return _Who(None, frozenset(), None, call.call_label, name)
        acting = (run.by_client_id, run.joined)
        if run.speaker_role != "guest":
            return _Who(None, frozenset(), None, call.call_label, name, acting)
        return _Who(run.by_client_id, run.joined, "guest", call.call_label, name, acting)

    async def _provider_now(self, provider: Client) -> Client | None:
        """El aparato como está AHORA (activo, no retirado, con `tools:provide`), no como declaró su
        catálogo; None si ya no vale o no se pudo comprobar."""
        try:
            fresh, _ = await db_client.revalidate(provider.key_hash)
        except (ClientNotFound, ClientInactive):
            return None
        except Exception as e:  # noqa: BLE001 — frontera con la BD: ante un fallo se deniega
            logger.warning("tools: aparato no revalidable: %s", describe_error(e))
            return None
        return fresh if fresh.id == provider.id and TOOLS_PROVIDE in fresh.scopes else None

    async def _run(
        self, call: PluginCall, conversation: Conversation | None, actor: Actor,
        *, audience_actor: Actor | None = None, approved: bool = False,
    ) -> tuple[CallResult, Provider | None, Decision]:
        """`actor` decides; `audience_actor` (the turn's, by default `actor`) sets the audience.
        `approved`: a person already approved this very call (see `_allowed`)."""

        def allowed(d: Decision) -> bool:
            return _allowed(d, approved)

        speaker = audience_actor or actor

        def decide_(provider: Provider, tool: ToolSpec) -> Decision:
            """`decide` with whoever decides (who approved, if anyone); a guest's turn stays a guest's."""
            d = decide(conversation, provider, tool, actor)
            if d.effect != "deny" and guest_refused(provider, speaker):
                return Decision("deny", "guest_speaker", d.level, d.action)
            return d

        generation = self._generation
        if conversation is None:
            return CallResult(False, error=NOT_ALLOWED), None, _UNRESOLVED
        try:
            may = await asyncio.to_thread(store.agent_may_use, conversation.agent, call.tool)
        except Exception as e:  # noqa: BLE001 — frontera con la BD: sin saberlo, no
            logger.warning("tools: agente no comprobable: %s", describe_error(e))
            may = False
        if not may:
            return CallResult(False, error=NOT_ALLOWED), None, _UNRESOLVED
        found = self._catalog.provider_of(call.tool, self._clock())
        if found is None:
            return CallResult(False, error=DEVICE_OFFLINE), None, _UNRESOLVED
        provider, tool, _ = found
        if isinstance(provider, GatewayProvider):
            return await self._run_gateway(
                call, conversation, provider, tool, actor,
                speaker=audience_actor or actor, approved=approved,
            )
        decision = decide_(provider, tool)
        if not allowed(decision):
            return CallResult(False, error=NOT_ALLOWED), provider, decision
        if not validate_args(tool.input_schema, call.args):
            return CallResult(False, error=INVALID_ARGS), provider, decision

        found = await self._wait_connected(call.tool)
        if found is None:
            return CallResult(False, error=DEVICE_OFFLINE), provider, decision
        # Tras la espera se vuelve a comprobar siempre: el aparato que vuelve (el mismo u otro
        # que tomó la familia) puede traer otro catálogo.
        provider, tool, _ = found
        decision = decide_(provider, tool)
        if not allowed(decision):
            return CallResult(False, error=NOT_ALLOWED), provider, decision
        if not validate_args(tool.input_schema, call.args):
            return CallResult(False, error=INVALID_ARGS), provider, decision
        # Y el aparato como está ahora, no como declaró: retirado, desactivado o sin `tools:provide`
        # no recibe nada aunque su catálogo siga en la gracia.
        fresh = await self._provider_now(provider)
        if fresh is None:
            lost = Decision("deny", "missing_scope", decision.level, decision.action)
            return CallResult(False, error=NOT_ALLOWED), provider, lost
        provider = fresh
        decision = decide_(provider, tool)
        if not allowed(decision):
            return CallResult(False, error=NOT_ALLOWED), provider, decision

        profile = None
        if conversation.owner_user_id is not None and (audience_actor or actor).speaker != "guest":  # no es ella
            profile = await self._profile(provider.id, conversation.owner_user_id)
        audience = audience_for(conversation, profile, audience_role(audience_actor or actor))

        device = self._events.device(provider.id)
        if device is None:
            return CallResult(False, error=DEVICE_OFFLINE), provider, decision
        # Sin await desde aquí hasta publicar: el tope y el registro de la pendiente son atómicos.
        if self._generation != generation:
            # `fail_all` pasó mientras esperaba (gracia o perfil): se cierra igual, sin mandarla.
            return CallResult(False, error=self._fail_outcome), provider, decision
        # La herramienta como está ahora: un admin pudo desactivarla (o reasignar la familia)
        # durante los await de arriba.
        now_found = self._catalog.provider_of(call.tool, self._clock())
        if now_found is None or now_found[0].id != provider.id:
            return CallResult(False, error=DEVICE_OFFLINE), provider, decision
        decision = decide_(provider, now_found[1])
        if not allowed(decision):
            return CallResult(False, error=NOT_ALLOWED), provider, decision
        if self._in_flight.get(provider.id, 0) >= MAX_IN_FLIGHT:
            return CallResult(False, error=DEVICE_BUSY), provider, decision
        call_id = uuid.uuid4().hex
        future: asyncio.Future[CallResult] = asyncio.get_running_loop().create_future()
        self._pending[call_id] = _Pending(provider.id, future)
        self._in_flight[provider.id] = self._in_flight.get(provider.id, 0) + 1
        try:
            deadline_ms = int(time.time() * 1000 + tool.timeout_s * 1000)
            device.publish_live({
                "type": "tool_call",
                "call_id": call_id,
                "tool": call.tool,
                "args": call.args,
                "audience": audience,
                "conversation": conversation.id,
                "deadline_ms": deadline_ms,
            })
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    "tools: tool_call enviado tool=%s provider=%s args_len=%d",
                    call.tool_label, provider.id, _result_size(call.args),
                )
            try:
                result = await asyncio.wait_for(future, tool.timeout_s)
            except TimeoutError:
                result = CallResult(False, error=TIMEOUT)
            return result, provider, decision
        finally:
            self._pending.pop(call_id, None)
            if not future.done():
                future.cancel()
            left = self._in_flight.get(provider.id, 1) - 1
            if left > 0:
                self._in_flight[provider.id] = left
            else:
                self._in_flight.pop(provider.id, None)

    async def _run_gateway(
        self, call: PluginCall, conversation: Conversation, provider: GatewayProvider,
        tool: ToolSpec, actor: Actor, *, speaker: Actor, approved: bool,
    ) -> tuple[CallResult, Provider | None, Decision]:
        """A gateway tool: the same permission and argument checks, then its handler, here.
        With `check`, an approval is the handler's business (it gets `approver` and refuses with
        `not_approved` if it needed one), so the ceiling is applied to whoever speaks; without it,
        a grant works as for a device's `sensitive` tool. Such a tool also needs the verdict of a
        prior `check` of this very call (`_take_verdict`), and its `approval` needs the grant.

        Audit note: for a `check` tool with a grant, `handle` records the approver as the actor,
        while the ceiling above was evaluated for the speaker (the approver may hold a role the
        speaker lacks; the handler decides what the approval covers)."""
        gateway = self._catalog.gateway_tool(call.tool)
        if gateway is None:
            return CallResult(False, error=DEVICE_OFFLINE), provider, _UNRESOLVED
        by_grant = approved and not tool.check
        decision = decide(conversation, provider, tool, actor if by_grant else speaker)
        if by_grant and decision.effect != "deny" and guest_refused(provider, speaker):
            decision = Decision("deny", "guest_speaker", decision.level, decision.action)
        if not _allowed(decision, by_grant):
            return CallResult(False, error=NOT_ALLOWED), provider, decision
        args = call.args
        if not isinstance(args, dict) or not validate_args(tool.input_schema, args):
            return CallResult(False, error=INVALID_ARGS), provider, decision
        # No await between the check and the increment: the cap is exact.
        if self._gateway_in_flight >= MAX_GATEWAY_IN_FLIGHT:
            return CallResult(False, error=DEVICE_BUSY), provider, decision
        verdict: tuple[str, str | None] | None = None
        if tool.check:
            # Never runs without a prior `check` verdict for this very call (single use); one that
            # asked for an approval also needs the grant that was taken for it.
            # The verdict (and so the approval) covers the arguments that were checked, never others.
            verdict = self._take_verdict(call, args)
            if verdict is None or (verdict[0] == "approval" and not approved):
                return CallResult(False, error=NOT_APPROVED), provider, decision
        self._gateway_in_flight += 1
        try:
            gateway_call = GatewayCall(
                call.tool, args, conversation, speaker, actor if approved else None,
                call.tool_call_id, checked=verdict[1] if verdict is not None else None,
            )
            try:
                value = await asyncio.wait_for(gateway.handler(gateway_call), tool.timeout_s)
            except TimeoutError:
                return CallResult(False, error=TIMEOUT), provider, decision
            except ToolFailure as e:
                return e.result(), provider, decision
            except Exception as e:  # noqa: BLE001 — boundary: a handler's failure never leaks its details
                logger.warning(
                    "tools: gateway tool failed tool=%s (%s)", call.tool_label, type(e).__name__
                )
                return CallResult(False, error=DEVICE_ERROR), provider, decision
            return _ok_result(value), provider, decision
        finally:
            self._gateway_in_flight -= 1

    async def check(self, call: PluginCall) -> CheckResult:
        """The plugin asks, before a gateway tool with `check` runs, whether this call needs an
        approval. Same conversation, turn actor, permissions and arguments as `handle`; the tool's
        check handler says `allow`, `approval` (with the text to show) or `deny`. Fails closed: an
        unknown or unavailable tool, a refusal, a bad argument, a slow or failing handler → `deny`.
        Nothing is recorded here: a call that runs is recorded by `handle`.

        An `allow` or `approval` verdict is remembered for `VERDICT_TTL_S` under (session,
        toolCallId, tool) with a digest of the checked arguments: the execution of a tool with
        `check` refuses (`not_approved`) unless it finds it for the same arguments, and uses it up
        either way. The whole check (the actor lookup included) is bounded by
        `CHECK_TIMEOUT_S` and counts against `MAX_GATEWAY_IN_FLIGHT`, like a handler."""
        try:
            result = await asyncio.wait_for(self._check(call), CHECK_TIMEOUT_S)
        except TimeoutError:
            logger.warning("tools: check timed out tool=%s", call.tool_label)
            return CheckResult("deny", reason="timeout")
        except Exception as e:  # noqa: BLE001 — boundary: a failing check never allows
            logger.warning("tools: check failed tool=%s (%s)", call.tool_label, type(e).__name__)
            return CheckResult("deny", reason="check_failed")
        if result.decision in ("allow", "approval"):
            self._put_verdict(call, result.decision, result.subject)
        return result

    async def _check(self, call: PluginCall) -> CheckResult:
        conversation = (
            self._conversations.get(call.session_key) if call.session_key is not None else None
        )
        gateway = self._catalog.gateway_tool(call.tool)
        found = self._catalog.provider_of(call.tool, self._clock())
        if conversation is None or gateway is None or gateway.check is None or found is None:
            return CheckResult("deny", reason="not_available")
        provider, tool, _ = found
        # No await between the check and the increment: the cap is exact.
        if self._gateway_in_flight >= MAX_GATEWAY_IN_FLIGHT:
            return CheckResult("deny", reason="busy")
        self._gateway_in_flight += 1
        try:
            # Como en `_run`: lo que el agente no puede usar ni se consulta (un fallo aquí, deny arriba).
            if not await asyncio.to_thread(store.agent_may_use, conversation.agent, call.tool):
                return CheckResult("deny", reason="not_allowed")
            who = self._who(call, conversation)
            actor = await self._actor(call, conversation, who)
            if decide(conversation, provider, tool, actor).effect != "allow":
                return CheckResult("deny", reason="not_allowed")
            args = call.args
            if not isinstance(args, dict) or not validate_args(tool.input_schema, args):
                return CheckResult("deny", reason="invalid_args")
            result = await gateway.check(GatewayCall(
                call.tool, args, conversation, actor, None, call.tool_call_id,
            ))
            if not isinstance(result, CheckResult):
                return CheckResult("deny", reason="invalid_check")
            # Who asked, for whoever approves (never to a log).
            result = with_origin(result, who.name, actor.speaker)
            # Only what goes on the wire is logged: `to_plugin` turns an odd decision into `deny`.
            logger.debug(
                "tools: check tool=%s decision=%s", call.tool_label, result.to_plugin()["decision"]
            )
            return result
        finally:
            self._gateway_in_flight -= 1

    def _verdict_key(self, call: PluginCall) -> tuple[str, str, str] | None:
        if not call.session_key or not call.tool_call_id:
            return None
        return call.session_key, call.tool_call_id, call.tool

    def _put_verdict(self, call: PluginCall, decision: str, subject: str | None) -> None:
        key = self._verdict_key(call)
        digest = _args_digest(call.args)
        if key is None or digest is None:
            return
        now = self._clock()
        for k in [k for k, (_, _, _, expiry) in self._verdicts.items() if expiry <= now]:
            del self._verdicts[k]
        self._verdicts.pop(key, None)  # a repeated check restarts its verdict (and its order)
        while len(self._verdicts) >= MAX_VERDICTS:
            del self._verdicts[next(iter(self._verdicts))]  # the oldest
        self._verdicts[key] = (decision, digest, subject, now + VERDICT_TTL_S)

    def _take_verdict(self, call: PluginCall, args: object) -> tuple[str, str | None] | None:
        """The verdict of this very call and its subject, used up; None if there is none, it expired or it was
        for other arguments (an approval of one act never covers another under the same id)."""
        key = self._verdict_key(call)
        entry = self._verdicts.pop(key, None) if key is not None else None
        if entry is None or entry[3] <= self._clock():
            return None
        decision, digest, subject, _ = entry
        return (decision, subject) if digest == _args_digest(args) else None

    async def _wait_connected(self, tool: str) -> tuple[Client, ToolSpec, bool] | None:
        """The connected device that serves `tool`; in its grace it waits up to `GRACE_WAIT_S`."""
        deadline = self._clock() + GRACE_WAIT_S
        while True:
            found = self._catalog.provider_of(tool, self._clock())
            if found is None:
                return None
            provider, spec, live = found
            if isinstance(provider, GatewayProvider):
                return None  # a gateway tool is not a device: it is never waited for
            if live:
                return provider, spec, True
            remaining = deadline - self._clock()
            if remaining <= 0:
                return None
            changed = self._changed
            try:
                await asyncio.wait_for(changed.wait(), min(remaining, _GRACE_POLL_S))
            except TimeoutError:
                pass

    async def _profile(self, client_id: str, user_id: str) -> str | None:
        try:
            return await asyncio.to_thread(store.profile_for, client_id, user_id)
        except Exception as e:  # noqa: BLE001 — frontera con la BD: sin perfil, el aparato lo trata como personal_data
            logger.warning("tools: perfil no disponible: %s", describe_error(e))
            return None

    async def _record(
        self,
        call: PluginCall,
        conversation: Conversation | None,
        provider: Provider | None,
        actor: Actor,
        decision: Decision,
        outcome: str,
        ms: int,
    ) -> None:
        tool = call.tool_label
        gateway_stats.tool_call(outcome)
        logger.info(
            "tools: llamada tool=%s provider=%s outcome=%s ms=%d",
            tool, provider.id if provider is not None else "-", outcome, ms,
        )
        try:
            await asyncio.to_thread(
                store.record_call,
                conversation_id=conversation.id if conversation is not None else None,
                user_id=conversation.owner_user_id if conversation is not None else None,
                provider_client_id=provider.id if provider is not None else None,
                tool=tool,
                outcome=outcome,
                ms=ms,
            )
        except Exception as e:  # noqa: BLE001 — frontera con la BD: el registro no tumba la llamada
            logger.warning("tools: registro de llamada fallido: %s", describe_error(e))
        # La auditoría unificada (nunca argumentos ni resultados): `audit` no levanta.
        await audit(
            actor, decision, resource_type="tool", resource_id=tool, target=tool,
            outcome=outcome, duration_ms=ms,
            conversation_id=conversation.id if conversation is not None else None,
            provider_device_id=provider.id if provider is not None else None,
            call_id=call.call_label,
        )

    # --- la respuesta del aparato ----------------------------------------------------------

    def resolve(self, client_id: str, call_id: str, body: dict) -> bool:
        """La respuesta del aparato. False si no existe, ya está cerrada o es de otro aparato."""
        pending = self._pending.get(call_id)
        if pending is None or pending.provider_id != client_id or pending.future.done():
            return False
        if body.get("ok") is True:
            result = _ok_result(body.get("result"))
        else:
            err = body.get("error")
            code = err if isinstance(err, str) and _ERROR_CODE.fullmatch(err) else None
            result = CallResult(False, error=DEVICE_ERROR, code=code)
        pending.future.set_result(result)
        return True

    def fail_all(self, outcome: str) -> None:
        """Cierra todas las pendientes con `outcome` (caída de OpenClaw). Su `handle` devuelve
        `CallResult(ok=False, error=outcome)`, que el enlace no manda, y la registra una vez.
        Las aún sin mandar (en la gracia o buscando el perfil) acaban igual antes de publicar."""
        self._generation += 1
        self._fail_outcome = outcome
        for pending in list(self._pending.values()):
            if not pending.future.done():
                pending.future.set_result(CallResult(False, error=outcome))
