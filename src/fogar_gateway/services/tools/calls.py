"""Las llamadas a herramientas de los aparatos (#480): del plugin al aparato y vuelta.

`ToolCalls.handle` recibe una llamada del plugin de OpenClaw, resuelve su conversación
(`ConversationIndex`), comprueba los permisos (`policy.may_use`), valida los argumentos, elige el
aparato (en su gracia de reconexión espera hasta `GRACE_WAIT_S` a que vuelva), aplica el tope de
`MAX_IN_FLIGHT` por aparato, le manda un evento `tool_call` en vivo por su `/events` (sin id ni
búfer: nunca se repite al reconectar) y espera su respuesta (`resolve`, desde
`POST /tools/calls/{call_id}`) hasta el `timeout_s` de la herramienta.

Toda llamada se registra una sola vez (`store.record_call`, el contador `tools` de
`gateway_stats` y una línea a INFO) con su `outcome` y sus `ms`. Nunca van a un log argumentos,
resultados ni etiquetas de perfiles: a DEBUG solo longitudes.
"""

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.stats import gateway_stats
from fogar_gateway.services.tools import store
from fogar_gateway.services.tools.catalog import ToolCatalog, ToolSpec, validate_args
from fogar_gateway.services.tools.policy import audience_for, may_use

logger = logging.getLogger(__name__)

MAX_IN_FLIGHT = 8  # por aparato
GRACE_WAIT_S = 3.0  # lo que espera una llamada a un aparato en su gracia de reconexión
MAX_RESULT_BYTES = 64 * 1024
_GRACE_POLL_S = 0.25  # respaldo si nadie avisa de un cambio del catálogo
_ERROR_CODE = re.compile(r"[a-z_]{1,64}")

OK = "ok"
NOT_ALLOWED = "not_allowed"
DEVICE_OFFLINE = "device_offline"
TIMEOUT = "timeout"
INVALID_ARGS = "invalid_args"
DEVICE_ERROR = "device_error"
DEVICE_BUSY = "device_busy"
ORCHESTRATOR_DISCONNECTED = "orchestrator_disconnected"
RESULT_TOO_LARGE = "result_too_large"


class _LiveDevice(Protocol):
    def publish_live(self, data: dict) -> None: ...


class _Events(Protocol):
    def device(self, client_id: str) -> _LiveDevice | None: ...


class _Conversations(Protocol):
    def get(self, session_key: str) -> Conversation | None: ...


@dataclass
class PluginCall:
    call_id: str  # el del plugin; el aparato ve otro, del gateway
    tool: str
    args: object  # lo que mandó el agente; `validate_args` rechaza lo que no sea un objeto
    session_key: str | None
    agent_id: str | None
    run_id: str | None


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


@dataclass
class _Pending:
    provider_id: str
    future: asyncio.Future[CallResult] = field(repr=False)


def _result_size(value: object) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


class ToolCalls:
    def __init__(
        self,
        catalog: ToolCatalog,
        events_hub: _Events,
        conversations: _Conversations,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._catalog = catalog
        self._events = events_hub
        self._conversations = conversations
        self._clock = clock
        self._pending: dict[str, _Pending] = {}
        self._in_flight: dict[str, int] = {}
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
        try:
            result, provider = await self._run(call, conversation)
        except asyncio.CancelledError:
            # Cancelada desde fuera: `_run` ya limpió; no se registra ni se traga.
            logger.debug("tools: llamada cancelada tool=%s", call.tool)
            raise
        ms = int((self._clock() - started) * 1000)
        await self._record(call.tool, conversation, provider, result.outcome, ms)
        return result

    async def _run(
        self, call: PluginCall, conversation: Conversation | None
    ) -> tuple[CallResult, Client | None]:
        generation = self._generation
        if conversation is None:
            return CallResult(False, error=NOT_ALLOWED), None
        found = self._catalog.provider_of(call.tool, self._clock())
        if found is None:
            return CallResult(False, error=DEVICE_OFFLINE), None
        provider, tool, _ = found
        if not may_use(conversation, provider, tool):
            return CallResult(False, error=NOT_ALLOWED), provider
        if not validate_args(tool.input_schema, call.args):
            return CallResult(False, error=INVALID_ARGS), provider

        found = await self._wait_connected(call.tool)
        if found is None:
            return CallResult(False, error=DEVICE_OFFLINE), provider
        # Tras la espera se vuelve a comprobar siempre: el aparato que vuelve (el mismo u otro
        # que tomó la familia) puede traer otro catálogo.
        provider, tool, _ = found
        if not may_use(conversation, provider, tool):
            return CallResult(False, error=NOT_ALLOWED), provider
        if not validate_args(tool.input_schema, call.args):
            return CallResult(False, error=INVALID_ARGS), provider

        profile = None
        if conversation.owner_user_id is not None:
            profile = await self._profile(provider.id, conversation.owner_user_id)
        audience = audience_for(conversation, profile)

        device = self._events.device(provider.id)
        if device is None:
            return CallResult(False, error=DEVICE_OFFLINE), provider
        # Sin await desde aquí hasta publicar: el tope y el registro de la pendiente son atómicos.
        if self._generation != generation:
            # `fail_all` pasó mientras esperaba (gracia o perfil): se cierra igual, sin mandarla.
            return CallResult(False, error=self._fail_outcome), provider
        if self._in_flight.get(provider.id, 0) >= MAX_IN_FLIGHT:
            return CallResult(False, error=DEVICE_BUSY), provider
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
                    call.tool, provider.id, _result_size(call.args),
                )
            try:
                result = await asyncio.wait_for(future, tool.timeout_s)
            except TimeoutError:
                result = CallResult(False, error=TIMEOUT)
            return result, provider
        finally:
            self._pending.pop(call_id, None)
            if not future.done():
                future.cancel()
            left = self._in_flight.get(provider.id, 1) - 1
            if left > 0:
                self._in_flight[provider.id] = left
            else:
                self._in_flight.pop(provider.id, None)

    async def _wait_connected(self, tool: str) -> tuple[Client, ToolSpec, bool] | None:
        """El proveedor conectado de `tool`; en la gracia espera hasta `GRACE_WAIT_S`."""
        deadline = self._clock() + GRACE_WAIT_S
        while True:
            found = self._catalog.provider_of(tool, self._clock())
            if found is None:
                return None
            if found[2]:
                return found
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
        tool: str,
        conversation: Conversation | None,
        provider: Client | None,
        outcome: str,
        ms: int,
    ) -> None:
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

    # --- la respuesta del aparato ----------------------------------------------------------

    def resolve(self, client_id: str, call_id: str, body: dict) -> bool:
        """La respuesta del aparato. False si no existe, ya está cerrada o es de otro aparato."""
        pending = self._pending.get(call_id)
        if pending is None or pending.provider_id != client_id or pending.future.done():
            return False
        if body.get("ok") is True:
            value = body.get("result")
            try:
                size = _result_size(value)
            except (TypeError, ValueError, RecursionError):
                size = MAX_RESULT_BYTES + 1
            if size > MAX_RESULT_BYTES:
                result = CallResult(False, error=DEVICE_ERROR, code=RESULT_TOO_LARGE)
            else:
                result = CallResult(True, result=value)
                logger.debug("tools: resultado result_len=%d", size)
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
