import asyncio
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager

from fogar_gateway.services.attachments import Attachment
from fogar_gateway.services.openclaw.client import (
    ORCHESTRATOR_ERROR,
    ORCHESTRATOR_UNAVAILABLE_ERROR,
    OpenClawClient,
    OrchestratorRequestError,
)
from fogar_gateway.services.openclaw.models import GatewayInfo
from fogar_gateway.services.orchestration import OrchestratorError
from fogar_gateway.services.reconnection import (
    ConnectionState,
    ServiceHealth,
    ServiceStatus,
    describe_error,
    health_attr,
    reconnect_with_backoff,
    traceback_no_message,
)
from fogar_gateway.services.teardown import Teardown, retrieve_outcome

logger = logging.getLogger(__name__)

# La conversación se está eliminando (o ya no existe): escribir en su clave la crearía vacía.
CONVERSATION_DELETING = "conversation_deleting"
# Lo que un `sessions.patch` ya enviado sigue contando como en vuelo aunque nadie lo espere.
# shortcut: pasado esto, uno tan lento podría recrear una sesión purgada; si se ve, purgar otra vez.
_LATE_PATCH_S = 240.0
# A device waiting for OpenClaw (a session's health check, a chat send) cuts the reconnect
# backoff short at most this often (CI2: without it a device waited up to max_backoff with
# OpenClaw already back). The public /ready never does.
DEMAND_WAKE_S = 2.0


def _log_task_failure(task: asyncio.Task) -> None:
    """Done-callback de las tareas de fondo (#221): su fallo se registra por tipo, también
    cuando nadie las espera (una tarea reemplazada o cancelada sin await)."""
    exc = None if task.cancelled() else task.exception()
    if exc is not None:
        logger.warning("OpenClaw: tarea de fondo falló (%s)", describe_error(exc))
        logger.debug("OpenClaw: %s", traceback_no_message(exc))


class ReconnectingOpenClawClient:
    """Wraps OpenClawClient with a single, endless reconnection loop (#272).

    One loop retries with capped exponential backoff (`initial_backoff` doubling up to
    `max_backoff`) for as long as OpenClaw is down: there is no exhaustion, no circuit
    breaker and no second slow-retry layer. While it runs the state is RECONNECTING (the
    gateway really never stops retrying). An explicit `trigger_reconnect()` cuts the
    current wait short and retries now; a device that needs OpenClaw (`ping(wake=True)`, a
    `send()` with no connection) does the same at most once per `DEMAND_WAKE_S`, never during
    the flap wait; `close()` stops the loop for good.

    Implements OrchestratorProtocol so FogarBridge needs no changes.
    Exposes gateway_info after successful connect.
    """

    state = health_attr("state")
    on_state_change = health_attr("on_state_change")
    _connected_at = health_attr("connected_at")
    _reconnect_attempts = health_attr("reconnect_attempts")
    _last_error = health_attr("last_error")

    def __init__(
        self,
        client: OpenClawClient,
        name: str,
        initial_backoff: float = 1.0,
        max_backoff: float = 60.0,
    ) -> None:
        self._client = client
        self._name = name
        self._initial_backoff = initial_backoff
        self._max_backoff = max_backoff
        self._health = ServiceHealth(name, ConnectionState.DEGRADED)
        self.gateway_info: GatewayInfo | None = None
        self._reconnect_task: asyncio.Task | None = None
        self._wake = asyncio.Event()  # set by trigger_reconnect() or a direct connect(): ends the backoff wait
        self._demand = asyncio.Event()  # set by _on_demand(): ends the backoff wait, not the flap wait
        self._demand_at = -DEMAND_WAKE_S  # monotonic time of the last demand wake
        self._closed = False  # G-52: tras close() nada vuelve a lanzar la reconexión
        # Register disconnect callback so the inner client notifies us on unexpected drops.
        self._client.on_disconnect = self._handle_disconnect
        # 5.0 PR 2b.2: called (synchronously, it must not block) after every successful
        # connect once wired; main.py hooks the channels' `pendingInputs` re-read to it.
        self.on_connected: Callable[[], None] | None = None
        # Las sessionKey a las que no se escribe (`ConversationIndex.sealed`, el mismo conjunto) y las
        # escrituras en vuelo de cada una: quien elimina espera a que no quede ninguna.
        self.sealed: set[str] = set()
        self._writing: Counter[str] = Counter()

    def writing(self, session_key: str) -> bool:
        return self._writing[session_key.lower()] > 0

    @contextmanager
    def _write(self, session_key: str) -> Iterator[None]:
        """Todo lo que puede crear o cambiar una sesión pasa por aquí. Sin `await` entre mirar y contar."""
        key = session_key.lower()
        if key in self.sealed:
            raise OrchestratorError(CONVERSATION_DELETING)
        self._writing[key] += 1
        try:
            yield
        finally:
            self._writing[key] -= 1
            if not self._writing[key]:
                del self._writing[key]

    def get_name(self) -> str:
        return self._name

    async def connect(self) -> None:
        try:
            self.gateway_info = await self._client.connect()
            self._health.mark_connected()
            self._wake.set()  # a loop sleeping in its backoff ends instead of lingering
            self._notify_connected()
        except Exception as e:  # noqa: BLE001 — frontera: el fallo arranca el reintento
            # Type/stable code only (#228): the text can carry OpenClaw-provided content.
            self._last_error = describe_error(e)
            logger.error(
                "[%s] initial connect failed (%s) — starting retry", self._name, self._last_error
            )
            logger.debug("[%s] connect traceback (no message): %s", self._name, traceback_no_message(e))
            self._ensure_loop()

    async def close(self) -> None:
        self._closed = True
        # G-52 (#221): Teardown termina el cierre aunque cancelen a quien llama y relanza
        # esa cancelación al final. Las tareas de reintento pueden estar cerrando un socket
        # a medio handshake (hasta el close_timeout de 10 s de websockets): de ahí los 12 s.
        # El cierre del cliente interno ya acota sus propios pasos (2+2+12 s).
        async with Teardown(f"[{self._name}] close") as td:
            await td.cancel(self._reconnect_task, "reconexión", timeout=12.0)
            await td.step(self._client.close(), "cierre del cliente OpenClaw")

    async def ping(self, *, wake: bool = False) -> bool:
        """`wake`: a device is waiting (a session's health check), so a reconnect loop sleeping
        its backoff retries now (`_on_demand`). /ready, which is public, never passes it."""
        if self.state != ConnectionState.CONNECTED:
            self._ensure_loop()
            if wake:
                self._on_demand()
            return False
        return await self._client.ping()

    async def send(
        self, text: str, session_key: str, *, queue_mode: str | None = None,
        attachments: Sequence[Attachment] = (),
    ) -> str:
        """`OpenClawClient.send`; sin conexión, `orchestrator_unavailable`. Raises
        OrchestratorError (a stable code), never anything else."""
        if self.state != ConnectionState.CONNECTED:
            self._ensure_loop()
            self._on_demand()
            raise OrchestratorError(ORCHESTRATOR_UNAVAILABLE_ERROR)
        try:
            with self._write(session_key):
                return await self._client.send(
                    text, session_key, queue_mode=queue_mode, attachments=attachments
                )
        except OrchestratorError:
            raise
        except Exception as e:  # noqa: BLE001 — frontera: el envío cede orchestrator_error
            logger.warning("[%s] send error (%s)", self._name, type(e).__name__)
            logger.debug("[%s] send traceback (no message): %s", self._name, traceback_no_message(e))
            raise OrchestratorError(ORCHESTRATOR_ERROR) from None

    async def abort_run(self, session_key: str, run_id: str) -> bool:
        """`OpenClawClient.abort_run`; sin conexión no sale nada y devuelve False (quien
        llama lo deja para la reconexión, `ConversationChannel._abort`)."""
        if self.state != ConnectionState.CONNECTED:
            return False
        await self._client.abort_run(session_key, run_id)
        return True

    async def request(self, method: str, params: dict, timeout: float = 10.0) -> dict:
        """Petición de lectura, del plugin Fogar, de aprobaciones o de grupos (`OpenClawClient.request`); sin conexión,
        `orchestrator_unavailable`."""
        if self.state != ConnectionState.CONNECTED:
            raise OrchestratorRequestError(ORCHESTRATOR_UNAVAILABLE_ERROR, sent=False)
        if method != "sessions.patch":
            return await self._client.request(method, params, timeout)

        async def write() -> dict:
            with self._write(str(params.get("key"))):
                return await self._client.request(method, params, _LATE_PATCH_S)

        # Aparte de quien la pide: aunque deje de esperar, cuenta hasta su respuesta o la caída.
        patch = asyncio.create_task(write(), name="sessions-patch")
        patch.add_done_callback(retrieve_outcome)
        try:
            return await asyncio.wait_for(asyncio.shield(patch), timeout)
        except TimeoutError:
            raise OrchestratorRequestError(ORCHESTRATOR_UNAVAILABLE_ERROR, timed_out=True) from None
        except OrchestratorRequestError:
            raise
        except OrchestratorError as e:
            raise OrchestratorRequestError(str(e), sent=False) from None

    async def media(self, source: str, session_key: str, message_id: str) -> bytes | None:
        """`OpenClawClient.media`; sin conexión, `orchestrator_unavailable`."""
        if self.state != ConnectionState.CONNECTED:
            raise OrchestratorRequestError(ORCHESTRATOR_UNAVAILABLE_ERROR)
        return await self._client.media(source, session_key, message_id)

    async def artifact(self, artifact_id: str, session_key: str) -> bytes:
        """`OpenClawClient.artifact`; sin conexión, `orchestrator_unavailable`."""
        if self.state != ConnectionState.CONNECTED:
            raise OrchestratorRequestError(ORCHESTRATOR_UNAVAILABLE_ERROR)
        return await self._client.artifact(artifact_id, session_key)

    def status(self) -> ServiceStatus:
        return self._health.status()

    def _set_state(self, state: ConnectionState) -> None:
        self._health.set_state(state)

    def _handle_disconnect(self) -> None:
        self._ensure_loop()

    def trigger_reconnect(self) -> bool:
        """Admin-facing entry point: retry now, without blocking on the handshake. Cuts the
        current backoff wait short (and resets the backoff); if an attempt is already in
        flight it is not duplicated. A no-op (False) while CONNECTED (it would tear down a
        healthy socket and fail in-flight turns) and after close()."""
        if self._closed or self.state == ConnectionState.CONNECTED:
            return False
        self._ensure_loop()
        self._wake.set()
        return True

    def _on_demand(self) -> None:
        """A device needs OpenClaw now: the loop's backoff wait ends (the attempt that asked
        still fails as today). At most once per DEMAND_WAKE_S, so insisting devices add at
        most one attempt per window."""
        now = time.monotonic()
        if now - self._demand_at >= DEMAND_WAKE_S:
            self._demand_at = now
            self._demand.set()

    def _ensure_loop(self) -> None:
        """Marks the service as reconnecting and starts the loop if it is not running (a
        live loop picks the new state up on its next attempt). No-op after close()."""
        if self._closed:
            return
        self._set_state(ConnectionState.RECONNECTING)
        if not self._reconnect_task or self._reconnect_task.done():
            self._wake.clear()
            self._reconnect_task = asyncio.create_task(self._reconnect_loop())
            self._reconnect_task.add_done_callback(_log_task_failure)

    async def _reconnect_loop(self) -> None:
        async def attempt() -> None:
            if self.state == ConnectionState.CONNECTED:
                return  # a direct connect() already recovered the service: nothing to do
            self.gateway_info = await self._client.connect()

        reconnected = await reconnect_with_backoff(
            attempt,
            self._health,
            initial_backoff=self._initial_backoff,
            max_backoff=self._max_backoff,
            max_duration=None,
            label=self._name,
            wake=self._wake,
            demand=self._demand,
        )
        if reconnected:
            self._notify_connected()

    def _notify_connected(self) -> None:
        hook = self.on_connected
        if hook is None:
            return
        try:
            hook()
        except Exception as e:  # noqa: BLE001 — frontera: hook externo; la conexión ya está hecha
            logger.warning("[%s] on_connected hook failed (%s)", self._name, describe_error(e))
            logger.debug("[%s] on_connected: %s", self._name, traceback_no_message(e))
