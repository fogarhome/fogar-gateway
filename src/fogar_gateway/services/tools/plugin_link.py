"""The link with OpenClaw's «Fogar» plugin (#480), over the gateway's operator connection.

The plugin offers the agent the tools that devices declare and the ones the gateway serves itself
(`GatewayTool`); the gateway talks to it with four methods the plugin registers in OpenClaw
(`PLUGIN_METHODS`):

- `fogar.hello` `{}` → `{"version", "families": {"tv": ["tv_activity", …]}, "capabilities"?: [...]}`:
  which families and tools the plugin knows (`known()`, what `parse_catalog` accepts; also the
  rule for a gateway tool) and what it can do (`sensitive_approval`, `call_check`).
- `fogar.catalog` `{"tools": [...], "audiences": {sessionKey: "household" | "person:<id>"}}`: the
  live catalog (without `confirm` tools or those an admin disabled, each with its effective
  `level`; `"check": true` on a tool the gateway is asked about before each call, and only to a
  plugin with `call_check`) and the audience of the conversations with activity in the last
  `AUDIENCE_DAYS` days, most recent first, at most `MAX_AUDIENCES`. Each audience is a string:
  plugin 0.1.0 rejects the whole catalog if a value is not (it ignores an extra field of a tool,
  such as `level`). The speaker's role only travels in the `audience` of the `tool_call` to the
  device. Coalesced: a burst of changes is one send.
- `fogar.nextCall` `{"waitMs": 25000, "catalogAware": true}` → `{"call": {...} | null,
  "needCatalog"?: true}`: a long wait; there are always two open and each message received is
  served in its own task. A message with `"kind": "check"` (plugin ≥ 0.6.0) is an approval query:
  it goes to `ToolCalls.check` and is answered with `fogar.result` `ok: true` and the decision; no
  `kind` or `"call"` is a normal call; any other kind is answered `unsupported_kind`.
  `needCatalog` (plugin ≥ 0.3.0, freshly reloaded and without a catalog) sends another
  `fogar.hello` (it may be another version) and with it `fogar.catalog`, coalesced like the rest;
  plugin 0.2.x ignores the key.
- `fogar.result` `{"callId", "ok", "result"?, "error"?, "code"?}`: the answer to a call or check.

Sin plugin (OpenClaw contesta `INVALID_REQUEST` al `fogar.hello`) el estado es `missing`: se
dice una vez y se reintenta tras cada reconexión y con espera creciente: `MISSING_FIRST_RETRY_S`,
el doble cada vez, hasta `MISSING_RETRY_S` (OpenClaw recién arrancado aún no lo ha cargado).
Si cae la conexión con OpenClaw, las llamadas en vuelo se cierran con `ToolCalls.fail_all` (una vez por caída) y
las esperas paran hasta `on_reconnected()` (o `RETRY_S` de respaldo). Una petición sin
respuesta a tiempo con la conexión viva (`timed_out`) no es una caída: una espera se reabre
en el acto y un `fogar.hello` queda en `error` hasta el reintento. `known()` guarda el último
hello bueno en una caída o un error; solo se vacía si el plugin falta.

Nunca va a un log un argumento ni un resultado: solo tipos, códigos y nombres de herramienta.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.teardown import Teardown, retrieve_outcome
from fogar_gateway.services.tools.calls import (
    ORCHESTRATOR_DISCONNECTED,
    CallResult,
    PluginCall,
)
from fogar_gateway.services.tools.catalog import CheckResult, GatewayProvider, ToolCatalog
from fogar_gateway.services.tools.policy import audience_key, visibility_of

logger = logging.getLogger(__name__)

# 25 s: el plugin 0.3.0 recorta ahí, para que una recarga de OpenClaw (60 s) drene las esperas.
POLL_WAIT_MS = 25000
POLL_TIMEOUT_S = 30.0
POLLS = 2
REQUEST_TIMEOUT_S = 10.0
MISSING_FIRST_RETRY_S = 5.0
MISSING_RETRY_S = 300.0
RETRY_S = 30.0  # sin conexión o con un hello fallido; la reconexión no espera a esto
POLL_ERROR_BACKOFF_S = 1.0  # una espera rechazada por otra causa: se reintenta sin martillear
CLOSE_CALLS_S = 2.0  # lo que `aclose` deja a las llamadas en vuelo para registrarse
# Un `needCatalog` como mucho cada tanto: un plugin que lo pide en bucle no martillea OpenClaw.
NEED_CATALOG_MIN_S = 5.0
MAX_UNKNOWN = 64
# Niveles que el agente puede usar (su techo es `operate`, `authz/engine.py`): lo demás no va al plugin.
AGENT_LEVELS = frozenset({"read", "operate"})
# A plugin that asks for a native approval before a `sensitive` tool runs (`fogar-openclaw` ≥ 0.5.0)
# gets those too; the gateway still runs one only with a grant (`ToolCalls`). Never `manage`.
SENSITIVE_APPROVAL = "sensitive_approval"
AGENT_LEVELS_WITH_APPROVAL = AGENT_LEVELS | {"sensitive"}
# A plugin that answers `kind: "check"` messages from `fogar.nextCall` (`fogar-openclaw` ≥ 0.6.0):
# only to it does the gateway offer tools with `check` (`ToolCalls.check`).
CALL_CHECK = "call_check"
UNSUPPORTED_KIND = "unsupported_kind"
AUDIENCE_DAYS = 7  # decisión de Sito: solo las conversaciones con actividad reciente
MAX_AUDIENCES = 200

OK = "ok"
MISSING = "missing"
UNKNOWN = "unknown"
ERROR = "error"

# OpenClaw 2026.11.13 contesta así a un método que nadie registró; `fogar.hello` no lleva
# parámetros, así que no tiene otra causa: el plugin no está.
_UNKNOWN_METHOD = "INVALID_REQUEST"
_DROP_CODES = frozenset({"orchestrator_unavailable", ORCHESTRATOR_DISCONNECTED})


class _Orchestrator(Protocol):
    async def request(self, method: str, params: dict, timeout: float = 10.0) -> dict: ...


class _Calls(Protocol):
    async def handle(self, call: PluginCall) -> CallResult: ...

    async def check(self, call: PluginCall) -> CheckResult: ...

    def fail_all(self, outcome: str) -> None: ...


def _parse_capabilities(payload: dict) -> frozenset[str]:
    """`capabilities` of `fogar.hello` (since plugin 0.5.0); missing or malformed means none."""
    raw = payload.get("capabilities")
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(c for c in raw if isinstance(c, str))


def _parse_families(payload: dict) -> tuple[str, dict[str, frozenset[str]]] | None:
    version = payload.get("version")
    families = payload.get("families")
    if not isinstance(version, str) or not isinstance(families, dict):
        return None
    known: dict[str, frozenset[str]] = {}
    for family, names in families.items():
        if not isinstance(family, str) or not isinstance(names, list):
            return None
        if not all(isinstance(n, str) for n in names):
            return None
        known[family] = frozenset(names)
    return version, known


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


class PluginLink:
    def __init__(
        self,
        orchestrator: _Orchestrator,
        calls: _Calls,
        catalog: ToolCatalog,
        conversations: Iterable[Conversation],
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        debounce_s: float = 0.2,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._orchestrator = orchestrator
        self._calls = calls
        self._catalog = catalog
        self._conversations = conversations
        self._clock = clock
        self._now = now  # el reloj de pared, para el corte de las audiencias
        self._sleep = sleep  # solo para las pausas entre intentos (los tests la controlan)
        self._debounce_s = debounce_s
        self._status = UNKNOWN
        self._answered = asyncio.Event()  # el plugin contestó (o falta) desde la última conexión
        self._version: str | None = None
        self._known: dict[str, frozenset[str]] = {}
        self._capabilities: frozenset[str] = frozenset()
        self._unknown_tools: list[str] = []
        self._missing_logged = False
        self._missing_tries = 0  # hellos seguidos sin plugin: la espera crece con ellos
        self._dropped = False  # `fail_all` ya se hizo por esta caída
        self._wake = asyncio.Event()
        self._catalog_dirty = False
        self._need_catalog_at: float | None = None  # el último `needCatalog` atendido
        self._supervisor: asyncio.Task[None] | None = None
        self._polls: list[asyncio.Task[None]] = []
        self._push_task: asyncio.Task[None] | None = None
        self._call_tasks: set[asyncio.Task[None]] = set()
        self._closed = False

    # --- lo que ven los demás --------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {
            "status": self._status,
            "version": self._version,
            "families": {f: sorted(names) for f, names in sorted(self._known.items())},
            "unknown_tools": list(self._unknown_tools),
        }

    def known(self) -> Mapping[str, frozenset[str]]:
        """Familias y herramientas que conoce el plugin: las del último `fogar.hello` bueno
        (también tras una caída o un error); `{}` antes del primero o si el plugin falta."""
        return self._known

    def note_unknown(self, names: Iterable[str]) -> None:
        """Herramientas que algún aparato declaró y el plugin no conoce (las más recientes,
        hasta `MAX_UNKNOWN`). Un `fogar.hello` bueno quita las que ya conoce."""
        for name in names:
            if name in self._unknown_tools:
                self._unknown_tools.remove(name)
            self._unknown_tools.append(name)
        del self._unknown_tools[:-MAX_UNKNOWN]

    # --- ciclo de vida ---------------------------------------------------------------------

    def start(self) -> None:
        if self._closed or self._supervisor is not None:
            return
        self._supervisor = asyncio.create_task(self._run(), name="tools-plugin-link")
        self._supervisor.add_done_callback(_log_task_failure)

    async def aclose(self) -> None:
        """Para el supervisor, las esperas y el envío del catálogo, y cierra las llamadas en
        vuelo con `fail_all`. Las que en `CLOSE_CALLS_S` (2 s) no han acabado se cancelan y
        esas no quedan en `tool_calls`: aceptable en el apagado."""
        self._closed = True
        async with Teardown("tools: enlace con el plugin") as td:
            await td.cancel(self._supervisor, "supervisor", timeout=2.0)
            for poll in list(self._polls):
                await td.cancel(poll, "espera larga", timeout=2.0)
            await td.cancel(self._push_task, "envío del catálogo", timeout=2.0)
            if self._call_tasks:
                # El gateway se apaga: las llamadas en vuelo se cierran y se registran; nada
                # vuelve al plugin (él las da por vencidas en su plazo).
                self._calls.fail_all(ORCHESTRATOR_DISCONNECTED)
                for task in list(self._call_tasks):
                    await td.wait(task, "llamada en vuelo", timeout=CLOSE_CALLS_S)
                for task in list(self._call_tasks):
                    await td.cancel(task, "llamada en vuelo", timeout=1.0)

    # --- avisos (en el loop) ---------------------------------------------------------------

    def on_reconnected(self) -> None:
        """OpenClaw volvió: hello, catálogo y esperas de nuevo, sin aguardar al reintento."""
        self._wake.set()

    async def refresh(self) -> str | None:
        """Otro `fogar.hello` ya (tras instalar el plugin): la versión que contesta, o None si no
        contesta bien. Uno bueno reenvía el catálogo y reabre las esperas, que la recarga corta;
        uno fallido también despierta al supervisor, que si no seguiría en esperas sin hello."""
        ok = await self._hello()
        self._wake.set()
        return self._version if ok else None

    def catalog_changed(self) -> None:
        """Programa un `fogar.catalog`; los cambios seguidos salen en un solo envío."""
        self._catalog_dirty = True
        if self._closed:
            return
        if self._push_task is None or self._push_task.done():
            self._push_task = asyncio.create_task(self._push_loop(), name="tools-catalog-push")
            self._push_task.add_done_callback(_log_task_failure)

    async def catalog_sent(self) -> None:
        """Vuelve cuando el plugin saludó tras la última conexión y no queda un catálogo por mandar (o a los
        `REQUEST_TIMEOUT_S`: sin plugin no hay a quién esperar)."""
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT_S):
                await self._answered.wait()
                if self._push_task is not None:
                    await asyncio.wait({self._push_task})
        except TimeoutError:
            logger.info("tools: el plugin Fogar no contesta; se sigue sin esperar al catálogo")

    # --- el supervisor ---------------------------------------------------------------------

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            if await self._hello():
                await self._serve_polls()
                if self._wake.is_set():
                    continue
            await self._pause(self._missing_delay() if self._status == MISSING else RETRY_S)

    def _missing_delay(self) -> float:
        """5 s, 10 s, 20 s… hasta `MISSING_RETRY_S`: si OpenClaw y el gateway arrancan a la vez,
        el plugin se carga segundos después del primer hello."""
        delay = MISSING_FIRST_RETRY_S * 2 ** min(max(self._missing_tries, 1) - 1, 6)
        return min(delay, MISSING_RETRY_S)

    async def _pause(self, seconds: float) -> None:
        if self._wake.is_set():
            return
        sleeper = asyncio.ensure_future(self._sleep(seconds))
        waker = asyncio.ensure_future(self._wake.wait())
        try:
            await asyncio.wait({sleeper, waker}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (sleeper, waker):
                if not task.done():
                    task.cancel()
                    task.add_done_callback(retrieve_outcome)

    def _set_status(self, status: str) -> None:
        if status != self._status:
            logger.info("tools: plugin Fogar %s → %s", self._status, status)
            self._status = status
        if status == UNKNOWN:
            self._answered.clear()
        else:
            self._answered.set()

    async def _hello(self) -> bool:
        try:
            payload = await self._orchestrator.request("fogar.hello", {}, REQUEST_TIMEOUT_S)
        except OrchestratorRequestError as e:
            if e.upstream_code == _UNKNOWN_METHOD:
                self._went_missing()
            elif str(e) in _DROP_CODES and not e.timed_out:
                self._note_drop()
            else:
                self._set_status(ERROR)
            return False
        parsed = _parse_families(payload)
        if parsed is None:
            logger.warning("tools: fogar.hello con una respuesta mal formada")
            self._set_status(ERROR)
            return False
        self._version, self._known = parsed
        self._capabilities = _parse_capabilities(payload)
        self._dropped = False
        self._missing_logged = False
        self._missing_tries = 0
        known_names = {n for names in self._known.values() for n in names}
        self._unknown_tools = [n for n in self._unknown_tools if n not in known_names]
        self._set_status(OK)
        self.catalog_changed()
        return True

    def _went_missing(self) -> None:
        self._known = {}
        self._version = None
        self._capabilities = frozenset()
        self._missing_tries += 1
        if not self._missing_logged:
            self._missing_logged = True
            logger.warning(
                "tools: el plugin Fogar no está en OpenClaw; sin él el agente no ve las "
                "herramientas de los aparatos (reintento desde %ds hasta cada %ds)",
                int(MISSING_FIRST_RETRY_S), int(MISSING_RETRY_S),
            )
        self._set_status(MISSING)

    def _note_drop(self) -> None:
        """La conexión con OpenClaw cayó: una vez por caída se cierran las llamadas en vuelo
        (sin cancelar sus tareas: `handle` las registra y no vuelven al plugin)."""
        self._set_status(UNKNOWN)
        if not self._dropped:
            self._dropped = True
            self._calls.fail_all(ORCHESTRATOR_DISCONNECTED)

    async def _serve_polls(self) -> None:
        """Abre las esperas y vuelve cuando una acaba (caída, plugin perdido) o hay que
        empezar de nuevo (`on_reconnected`); cierra las que queden."""
        self._polls = [
            asyncio.create_task(self._poll(), name=f"tools-poll-{i}") for i in range(POLLS)
        ]
        waker = asyncio.ensure_future(self._wake.wait())
        try:
            await asyncio.wait({*self._polls, waker}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            async with Teardown("tools: esperas del plugin") as td:
                await td.cancel(waker, "aviso de reconexión")
                for poll in self._polls:
                    await td.cancel(poll, "espera larga", timeout=2.0)
            self._polls = []

    async def _poll(self) -> None:
        refused = 0  # rechazos seguidos: solo el primero va a WARNING
        while True:
            try:
                payload = await self._orchestrator.request(
                    "fogar.nextCall",
                    {"waitMs": POLL_WAIT_MS, "catalogAware": True},
                    POLL_TIMEOUT_S,
                )
            except OrchestratorRequestError as e:
                if e.timed_out:
                    continue  # sin respuesta a tiempo con la conexión viva: otra espera
                if str(e) in _DROP_CODES:
                    self._note_drop()
                    return
                if e.upstream_code == _UNKNOWN_METHOD:
                    self._went_missing()
                    return
                refused += 1
                logger.log(
                    logging.WARNING if refused == 1 else logging.DEBUG,
                    "tools: fogar.nextCall rechazada (code=%s)", e.upstream_code,
                )
                await asyncio.sleep(POLL_ERROR_BACKOFF_S)
                continue
            refused = 0
            if payload.get("needCatalog") is True:
                self._on_need_catalog()
            raw = payload.get("call")
            if raw is not None:
                self._dispatch(raw)

    def _on_need_catalog(self) -> None:
        """El plugin se recargó y está vacío: otro hello, que reenvía el catálogo (puede ser otra
        versión, instalada directamente en OpenClaw), salvo si ya se atendió uno hace menos de
        `NEED_CATALOG_MIN_S` (el siguiente que pida tras la ventana sí se atiende)."""
        now = self._clock()
        if self._need_catalog_at is not None and now - self._need_catalog_at < NEED_CATALOG_MIN_S:
            return
        self._need_catalog_at = now
        self._spawn(self._hello_again())

    async def _hello_again(self) -> None:
        # Las esperas siguen abiertas: cortarlas perdería la llamada que el plugin diera a una.
        if not await self._hello():
            self._wake.set()  # el supervisor reintenta, que en esperas no hace hello

    # --- las llamadas ----------------------------------------------------------------------

    def _dispatch(self, raw: object) -> None:
        if not isinstance(raw, dict):
            logger.warning("tools: fogar.nextCall con una llamada mal formada")
            return
        call_id = raw.get("callId")
        tool = raw.get("tool")
        if not isinstance(call_id, str) or not call_id or not isinstance(tool, str):
            logger.warning("tools: fogar.nextCall con una llamada sin callId o tool")
            return
        kind = raw.get("kind")
        if kind not in (None, "call", "check"):
            # Not a kind this gateway knows: the plugin must not wait for the full timeout.
            logger.warning("tools: fogar.nextCall with an unsupported kind")
            self._spawn(self._send(call_id, {"ok": False, "error": UNSUPPORTED_KIND}, "?"))
            return
        args = raw.get("args")
        if args is None:
            args = {}  # a tool with no arguments
        call = PluginCall(
            call_id=call_id,
            tool=tool,
            args=args,  # un no-objeto lo rechaza `handle` (invalid_args) y queda registrado
            session_key=_str_or_none(raw.get("sessionKey")),
            agent_id=_str_or_none(raw.get("agentId")),
            run_id=_str_or_none(raw.get("runId")),
            tool_call_id=_str_or_none(raw.get("toolCallId")),
        )
        self._spawn(self._serve_check(call) if kind == "check" else self._serve(call))

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro, name="tools-call")
        self._call_tasks.add(task)
        task.add_done_callback(self._call_tasks.discard)
        task.add_done_callback(_log_task_failure)

    async def _serve(self, call: PluginCall) -> None:
        result = await self._calls.handle(call)
        if result.error == ORCHESTRATOR_DISCONNECTED:
            return  # closed by the drop: nobody to answer
        await self._send(call.call_id, result.to_plugin(), call.tool_label)

    async def _serve_check(self, call: PluginCall) -> None:
        """A `kind: "check"` message: the answer is always `ok: true` with the decision (a failing
        check is a `deny`, decided by `ToolCalls.check`); the plugin blocks on anything else."""
        result = await self._calls.check(call)
        await self._send(call.call_id, {"ok": True, "result": result.to_plugin()}, call.tool_label)

    async def _send(self, call_id: str, body: dict[str, Any], tool_label: str) -> None:
        try:
            await self._orchestrator.request(
                "fogar.result", {"callId": call_id, **body}, REQUEST_TIMEOUT_S
            )
        except OrchestratorRequestError as e:
            # The plugin gives it up on its own deadline.
            logger.warning(
                "tools: fogar.result did not arrive tool=%s (%s, code=%s)",
                tool_label, e, e.upstream_code,
            )

    # --- el catálogo -----------------------------------------------------------------------

    async def _push_loop(self) -> None:
        while self._catalog_dirty:
            await asyncio.sleep(self._debounce_s)
            self._catalog_dirty = False
            if self._status != OK:
                return  # el próximo hello bueno lo manda
            await self._push_catalog()

    def _active(self) -> list[Conversation]:
        """Las conversaciones con actividad en los últimos `AUDIENCE_DAYS` días, la más reciente
        primero, como mucho `MAX_AUDIENCES`."""
        since = self._now() - timedelta(days=AUDIENCE_DAYS)
        active = sorted(
            (c for c in self._conversations if c.active_at is not None and c.active_at >= since),
            key=lambda c: c.active_at or since,
            reverse=True,
        )
        return active[:MAX_AUDIENCES]

    def _catalog_payload(self) -> dict[str, Any]:
        # Solo lo que el agente puede llegar a usar: sin `confirm`, activas y bajo su techo.
        # (`decide` vuelve a comprobarlo en cada llamada; esto evita ruido en el plugin.)
        # `sensitive` only to a plugin that asks for approval before running one.
        levels = (
            AGENT_LEVELS_WITH_APPROVAL if SENSITIVE_APPROVAL in self._capabilities else AGENT_LEVELS
        )
        checks = CALL_CHECK in self._capabilities
        tools = [
            {
                "name": spec.name,
                "description": spec.description,
                "input_schema": spec.input_schema,
                "timeout_s": spec.timeout_s,
                "level": spec.level,  # el efectivo (suelo del gateway), no el declarado
                "online": online,
                "visibility": visibility_of(provider),
                **({"check": True} if spec.check else {}),
            }
            for provider, spec, online in self._catalog.snapshot(self._clock())
            if not spec.confirm and spec.enabled and spec.level in levels
            # Tools with `check` only to a plugin that asks; a gateway tool only if the plugin knows
            # its family and name (the rule `parse_catalog` applies to a device's).
            and (checks or not spec.check)
            and (
                not isinstance(provider, GatewayProvider)
                or spec.name in self._known.get(provider.family, frozenset())
            )
        ]
        audiences = {c.session_key: audience_key(c) for c in self._active()}
        return {"tools": tools, "audiences": audiences}

    async def _push_catalog(self) -> None:
        payload = self._catalog_payload()
        try:
            await self._orchestrator.request("fogar.catalog", payload, REQUEST_TIMEOUT_S)
        except OrchestratorRequestError as e:
            # Se reintenta con el próximo cambio o la próxima reconexión.
            logger.warning("tools: fogar.catalog no llegó (%s, code=%s)", e, e.upstream_code)
            return
        logger.debug(
            "tools: catálogo enviado tools=%d audiences=%d",
            len(payload["tools"]), len(payload["audiences"]),
        )


def _log_task_failure(task: asyncio.Task[Any]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("tools: tarea del enlace falló (%s)", describe_error(exc))
