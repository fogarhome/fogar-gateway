import asyncio
import json
import logging
import re
import ssl
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
import websockets
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from fogar_gateway.core.config import settings
from fogar_gateway.core.logging import fingerprint_key, pin_websockets_logging
from fogar_gateway.core.session_key import AGENT_ID_PATTERN
from fogar_gateway.services.attachments import LIMITS, NOT_ALLOWED, TOO_LARGE, Attachment
from fogar_gateway.services.openclaw import frames
from fogar_gateway.services.openclaw.closed_agents import valid_patch
from fogar_gateway.services.openclaw.device import (
    DeviceFileError,
    DeviceIdentity,
    DeviceStore,
    StoredDeviceToken,
    build_auth_payload_v3,
)
from fogar_gateway.services.openclaw.dispatcher import FrameDispatcher
from fogar_gateway.services.openclaw.failures import (
    ORCHESTRATOR_ERROR,
)
from fogar_gateway.services.openclaw.models import (
    AuthMethod,
    GatewayInfo,
    IdentityError,
    OrchestratorAccess,
    approve_command,
)
from fogar_gateway.services.openclaw.registry import TurnRegistry
from fogar_gateway.services.orchestration import OrchestratorError
from fogar_gateway.services.reconnection import describe_error, traceback_no_message
from fogar_gateway.services.teardown import Teardown
from fogar_gateway.services.text import without_lone_surrogates

logger = logging.getLogger(__name__)

_DEFAULT_KEEPALIVE_S = 12.0
_MIN_KEEPALIVE_S = 1.0

# Stable error content delivered to every in-flight turn when the OpenClaw connection
# ends (clean close, error or teardown). Never a raw exception string (G-03/G-04).
ORCHESTRATOR_DISCONNECTED_ERROR = "orchestrator_disconnected"

# Other stable error contents (#228): fixed text, never `str(e)` nor OpenClaw's own error
# text. They reach WS clients as `TURN_ERROR.message` and /v1 callers as the error body.
ORCHESTRATOR_SEND_FAILED_ERROR = "orchestrator_send_failed"  # chat.send could not be written
ORCHESTRATOR_UNAVAILABLE_ERROR = "orchestrator_unavailable"  # not connected / reconnecting
MESSAGE_TOO_LARGE_ERROR = "message_too_large"  # its frame is over OpenClaw's `maxPayload`: not sent
# ORCHESTRATOR_ERROR and the specific failure codes (#397) live in services/openclaw/failures.py
# (stdlib, imported here: defining them here would be a circular import).
ORCHESTRATOR_HANDSHAKE_FAILED_ERROR = "orchestrator_handshake_failed"  # connect() handshake
# OpenClaw accepted the token but waits for the operator to approve this device (`last_error`).
ORCHESTRATOR_PAIRING_REQUIRED_ERROR = "orchestrator_pairing_required"
# OpenClaw asks for device identity but the gateway could not send it (identity file unusable,
# or a challenge without nonce): approving on OpenClaw would not help.
ORCHESTRATOR_DEVICE_IDENTITY_REQUIRED_ERROR = "orchestrator_device_identity_required"


# Métodos que `request()` deja llamar (M19): solo lectura (`operator.read`). De los de admin, solo
# salen `config.patch`, solo con uno de los cambios de `closed_agents` (`AGENT_METHODS`), y los borrados
# (`DELETE_METHODS`).
# `config.get` llega con los secretos tapados; aun así, su contenido no va a logs ni a clientes.
READ_METHODS = frozenset({
    "sessions.list", "chat.history", "config.get", "agents.list", "artifacts.download",
})
# Una lectura más lenta deja una línea en el log: de ella depende lo que tarda un chat en abrirse.
SLOW_READ_S = 0.5
# A file of a message (`media`, `artifact`): the most a client can send, and the time to read it whole.
# shortcut: a larger one is `attachment_too_large`; stream it if anyone needs it.
MEDIA_MAX_BYTES = LIMITS["total_bytes"]
_MEDIA_TIMEOUT_S = 20.0
# Why OpenClaw does not hand out a file of a reply, by the `reason` of its refusal; `unspecified` with an
# `INVALID_REQUEST` is an OpenClaw without the method.
_ARTIFACT_REFUSALS = {
    "artifact_not_found": "attachment_deleted", "artifact_file_expired": "attachment_expired",
    "artifact_download_unsupported": NOT_ALLOWED, "MISSING_SCOPE": NOT_ALLOWED,
}
# Los métodos del plugin «Fogar» de OpenClaw (#480): el enlace de las herramientas de los
# aparatos (`services/tools/plugin_link.py`). Los registra el plugin, no OpenClaw.
PLUGIN_METHODS = frozenset({"fogar.hello", "fogar.catalog", "fogar.nextCall", "fogar.result"})
# Command and plugin approvals (chat UI piece 2, `services/approvals.py`): recover the pending
# ones and answer one already authorized by `authorize` in the gateway.
APPROVAL_METHODS = frozenset({
    "exec.approval.list", "plugin.approval.list", "exec.approval.resolve", "plugin.approval.resolve",
})
# Conversation groups: OpenClaw's own catalog (`sessions.groups.*`) and a session's `category`.
# `sessions.patch` also changes the model, archive and admin fields: `request()` refuses it with
# any key set but one of `PATCH_SHAPES`, so only the group (`category`), the automatic title
# (`autoLabel`, never the unique `label`) or restoring an archived session (`archived: false`,
# never archiving) can ever be changed.
GROUP_METHODS = frozenset({
    "sessions.groups.list", "sessions.groups.create", "sessions.groups.rename",
    "sessions.groups.delete", "sessions.patch",
})
PATCH_SHAPES = frozenset({
    frozenset({"key", "category"}), frozenset({"key", "autoLabel"}),
    frozenset({"key", "archived", "expectedSessionId"}),
})
# The only params of `sessions.title.prepare` the gateway sends: never `model` (it would pick
# the model that runs), `catalogId` or `incognito`.
TITLE_PREPARE_KEYS = frozenset({"agentId", "message"})
# Conversation titles (#451): `sessions.title.prepare` (`operator.write`) asks the utility model
# for a title and writes nothing; the title is stored with `sessions.patch {key, autoLabel}`.
TITLE_METHODS = frozenset({"sessions.title.prepare"})
# A person's own agent (`services/personal_agents.py`): create it closed and check what it is offered.
# `sessions.create` opens the empty session the check needs, never one of a conversation.
AGENT_METHODS = frozenset({"config.patch", "sessions.create", "tools.effective"})
# Eliminar una conversación (`operator.admin`): siempre con `purge` (sin él OpenClaw guarda una copia)
# y con la sesión que se acaba de leer.
# Un agente entero, con sus archivos (`agents.delete`), solo uno de Fogar y pasado su plazo (`AgentSetup.erase`).
DELETE_METHODS = frozenset({"sessions.delete", "agents.delete"})
_REQUEST_METHODS = (
    DELETE_METHODS | READ_METHODS | PLUGIN_METHODS | APPROVAL_METHODS | GROUP_METHODS | TITLE_METHODS | AGENT_METHODS
)


def check_session_key(agent_id: str) -> str:
    return f"agent:{agent_id}:fogar-check"


class OrchestratorRequestError(RuntimeError):
    """Una petición (`request()`) no obtuvo respuesta. Su mensaje es siempre un código
    estable: `orchestrator_unavailable` (sin conexión, envío fallido, sin respuesta a tiempo),
    `orchestrator_disconnected` (la conexión cayó esperando la respuesta) u
    `orchestrator_error` (OpenClaw la rechazó). En este último caso `upstream_code` lleva el
    `code` de OpenClaw saneado (`_safe_error_code`: un identificador o `unspecified`), nunca
    su mensaje. `timed_out` dice que no hubo respuesta a tiempo con la conexión viva (el
    código sigue siendo `orchestrator_unavailable`): no es una caída. `sent` False: seguro que no
    llegó a salir. `reason`: el `details.reason` del rechazo (de un archivo, su `type`
    o su `code`), saneado como `upstream_code`. Un archivo (`media`, `artifact`) puede dar además un código `attachment_*`."""

    def __init__(
        self, code: str, upstream_code: str | None = None, *, timed_out: bool = False,
        sent: bool = True, reason: str | None = None,
    ) -> None:
        super().__init__(code)
        self.upstream_code = upstream_code
        self.timed_out = timed_out
        self.sent = sent
        self.reason = reason


class OrchestratorHandshakeError(RuntimeError):
    """The OpenClaw v4 handshake failed or got an unexpected/malformed frame. The message
    is the fixed code: it never carries the offending frame or OpenClaw's error text."""

    stable_code = ORCHESTRATOR_HANDSHAKE_FAILED_ERROR

    def __init__(self) -> None:
        super().__init__(ORCHESTRATOR_HANDSHAKE_FAILED_ERROR)


class OrchestratorRejectedError(OrchestratorHandshakeError):
    """OpenClaw answered `connect` with `ok:false` (wrong or missing token, rate limit…): the
    same stable code; `fogar-gw onboard` tells it apart from a malformed or unexpected frame."""


class OrchestratorStartingError(OrchestratorHandshakeError):
    """OpenClaw was still starting (startup-sidecars) when the retry budget ran out: the same
    stable code, but not a rejected token (`fogar-gw onboard` tells them apart)."""


class OrchestratorPairingRequired(OrchestratorRejectedError):
    """OpenClaw answered `connect` with `NOT_PAIRED` / `details.code: PAIRING_REQUIRED` to a
    connect that carried the device proof: the operator has to approve this device once with
    `openclaw devices approve <request_id>`. OpenClaw checks the credential before pairing, so
    the credential in `auth_method` was accepted (`fogar-gw onboard` claims the shared token
    only when that is what was sent). Its own stable code, so `last_error` says it;
    `request_id` is the pending request (sanitized, or None)."""

    stable_code = ORCHESTRATOR_PAIRING_REQUIRED_ERROR

    def __init__(self, request_id: str | None, auth_method: AuthMethod = "shared_token") -> None:
        RuntimeError.__init__(self, ORCHESTRATOR_PAIRING_REQUIRED_ERROR)
        self.request_id = request_id
        self.auth_method = auth_method


class OrchestratorDeviceIdentityRequired(OrchestratorRejectedError):
    """OpenClaw asks for device identity (`PAIRING_REQUIRED` or `DEVICE_IDENTITY_REQUIRED`) but
    this connect carried no device proof: `cause` says why (`identity_file_invalid`: the
    identity file is unusable or cannot be created; `challenge_without_nonce`: nothing to
    sign). Approving anything on OpenClaw would not help, so it is not a pairing request."""

    stable_code = ORCHESTRATOR_DEVICE_IDENTITY_REQUIRED_ERROR

    def __init__(self, cause: IdentityError) -> None:
        RuntimeError.__init__(self, ORCHESTRATOR_DEVICE_IDENTITY_REQUIRED_ERROR)
        self.cause = cause


class _DeviceTokenRejected(Exception):
    """Internal: OpenClaw refused the stored device token (already dropped); never escapes
    _do_connect, which retries once with the shared token."""


# `details.code` that mean the stored device token no longer works (revoked, rotated, device
# removed → device_token_mismatch; approved scopes narrowed → scope_mismatch). Server 2026.10.5,
# `resolveConnectAuthDecisionCore` + `connect-error-details`.
_DEVICE_TOKEN_REJECTED = frozenset({"AUTH_DEVICE_TOKEN_MISMATCH", "AUTH_SCOPE_MISMATCH"})
_PAIRING_REQUIRED = "PAIRING_REQUIRED"
_IDENTITY_REQUIRED = frozenset({_PAIRING_REQUIRED, "DEVICE_IDENTITY_REQUIRED"})
# OpenClaw's own PAIRING_CONNECT_REQUEST_ID_PATTERN: anything else is not echoed.
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


def _pairing_request_id(details: object) -> str | None:
    rid = details.get("requestId") if isinstance(details, dict) else None
    return rid if isinstance(rid, str) and _REQUEST_ID_RE.fullmatch(rid) else None


@dataclass
class _AuthPlan:
    """What one `connect` sends: credential, scopes and (if the challenge has a nonce and the
    identity is usable) the signed device block; `identity_error` says why there is none."""

    method: AuthMethod
    token: str = field(repr=False)
    scopes: list[str] = field(default_factory=list)
    identity: DeviceIdentity | None = None
    stored: StoredDeviceToken | None = None
    device: dict | None = None
    identity_error: IdentityError | None = None


# OpenClaw ≥2026.11 answers `connect` with a retryable UNAVAILABLE while its startup sidecars
# boot (docs/openclaw-protocol.md): connect() retries the handshake within this budget.
_STARTUP_RETRY_BUDGET_S = 30.0
_STARTUP_RETRY_MAX_WAIT_S = 5.0  # per wait, whatever retryAfterMs says


class _StartupPending(Exception):
    """Internal: OpenClaw is still starting; never escapes _do_connect."""

    def __init__(self, wait_s: float) -> None:
        super().__init__()
        self.wait_s = wait_s


def _startup_retry_after_s(error: object) -> float | None:
    """Wait before the next handshake if `error` is OpenClaw's startup-sidecars UNAVAILABLE
    (its own test: code, retryable and details.reason), else None. Like its reference
    client: retryAfterMs missing/invalid → 500 ms, never below 100 ms; capped here at
    _STARTUP_RETRY_MAX_WAIT_S."""
    if not isinstance(error, dict):
        return None
    details = error.get("details")
    if not (
        error.get("code") == "UNAVAILABLE"
        and error.get("retryable") is True
        and isinstance(details, dict)
        and details.get("reason") == "startup-sidecars"
    ):
        return None
    ms = error.get("retryAfterMs")
    if isinstance(ms, bool) or not isinstance(ms, int | float) or not ms >= 0:  # `not >=` catches NaN
        ms = 500
    # Clamp before dividing: a huge int / 1000 raises OverflowError.
    return max(100, min(ms, _STARTUP_RETRY_MAX_WAIT_S * 1000)) / 1000


# Inbound frame size limit (G-05). websockets defaults to 1 MiB while OpenClaw announces
# up to 25 MiB in hello-ok's policy.maxPayload; a larger frame closed the socket with
# 1009 and dropped every multiplexed session. The connect happens *before* hello-ok, so
# the limit starts at the documented server default (or the last announced value on a
# reconnect) and is re-aligned with the announced maxPayload right after hello-ok.
_DEFAULT_MAX_PAYLOAD = 26_214_400  # 25 MiB, OpenClaw's documented maxPayload
_MIN_FRAME_LIMIT = 1_048_576  # 1 MiB floor: never below websockets' own default
_MAX_FRAME_LIMIT = 67_108_864  # 64 MiB cap: bounds memory if the server announces more


def _frame_limit(announced: object) -> int:
    """Clamp an announced maxPayload to [_MIN_FRAME_LIMIT, _MAX_FRAME_LIMIT]; anything
    that is not a positive int falls back to _DEFAULT_MAX_PAYLOAD."""
    if isinstance(announced, bool) or not isinstance(announced, int) or announced <= 0:
        announced = _DEFAULT_MAX_PAYLOAD
    return max(_MIN_FRAME_LIMIT, min(announced, _MAX_FRAME_LIMIT))


# shortcut: alias kept only because src/fogar_gateway/api/openai_routes.py imports it; drop it when that
# import moves to fogar_gateway.services.reconnection.
_traceback_no_message = traceback_no_message

_SAFE_CODE_RE = re.compile(r"[A-Za-z0-9_.:-]{1,48}")


def _safe_error_code(error: object) -> str:
    """The short `code` OpenClaw attaches to an `error`, for operator diagnostics (#228).
    Only returned when it is a plain identifier; anything else (no code, wrong type, long,
    spaces/newlines) is `unspecified`. The `message`/body is never read."""
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, str) and _SAFE_CODE_RE.fullmatch(code):
        return code
    return "unspecified"


def _loads_frame(raw: str | bytes):
    """json.loads de una trama de OpenClaw sin surrogates sueltos (G-r3-1): romperían después
    todo encode a UTF-8 (la salida al cliente, /admin, /v1). Solo re-codifica si la trama trae
    un escape de surrogate o es binaria. El texto de un evento `chat` (`deltaText`, `message`) queda intacto:
    un emoji puede llegar partido entre dos deltas y lo junta y limpia ChatTextTracker (B-r4-1)."""
    frame = json.loads(raw)  # bytes: json.loads detecta la codificación y conserva los surrogates
    # C-r4-1: una trama binaria puede traer un surrogate crudo sin el escape \ud: se limpia
    # siempre (OpenClaw manda texto; el binario es raro).
    if not isinstance(raw, bytes) and "\\ud" not in raw and "\\uD" not in raw:
        return frame
    if not isinstance(frame, dict):
        return without_lone_surrogates(frame)  # _handle_raw_frame lo rechaza igual
    original = frame.get("payload")
    con_payload = isinstance(original, dict)
    payload: dict = original if isinstance(original, dict) else {}
    routing = _routing(frame, payload)
    text = {}
    if frame.get("event") == "chat":
        text = {k: payload.pop(k) for k in ("deltaText", "message") if k in payload}
    claves = len(frame)
    frame = without_lone_surrogates(frame)
    limpio = frame.get("payload")
    # B-r6-2: una clave de primer nivel que choca al limpiar ("payload\ud800", "id\ud800")
    # pisa otra; un payload objeto que deja de serlo, igual.
    if len(frame) != claves or (con_payload and not isinstance(limpio, dict)):
        raise ValueError("lone surrogate in a frame key")
    # B-r7-1: sin `and con_payload`: un "payload\ud800" que limpio aparece como payload
    # trae su sessionKey y el chequeo de enrutado de abajo lo descarta.
    payload = limpio if isinstance(limpio, dict) else {}
    # B-r5-1, B-r6-1: una clave limpiada sería la de otra sesión, turno o petición (también en
    # un `res` de error sin payload); la trama se descarta (_listen).
    if _routing(frame, payload) != routing:
        raise ValueError("lone surrogate in a routing key")
    payload.update(text)
    return frame


def _routing(frame: dict, payload: dict) -> list:
    """Lo que enruta una trama: su `id` (respuesta a una petición) y las claves de sesión y
    turno del payload (`runIds`: los turnos que cortó un `chat.abort`)."""
    return [frame.get("id"), payload.get("runIds"), *(payload.get(k) for k in _ROUTING_KEYS)]


_ROUTING_KEYS = ("sessionKey", "runId")


def _log_safe(value: object) -> str:
    """Server-provided scalar rendered for a log line: short, single-line."""
    return str(value).replace("\n", " ").replace("\r", " ")[:40]


class OpenClawClient:
    """Single persistent WebSocket to OpenClaw, multiplexed across all sessions.

    _listen receives every frame and calls dispatcher.dispatch() — no routing logic here.
    Health pings bypass the dispatcher via _health_futures (they have no session key).
    """

    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        turn_registry: TurnRegistry,
        dispatcher: FrameDispatcher,
        device_store: DeviceStore | None = None,
        access: OrchestratorAccess | None = None,
        use_device_token: bool = True,
        tls: bool = False,
    ) -> None:
        # Key of the stored device token: the configured OpenClaw `host:port`.
        self._gateway = f"{host}:{port}"
        self._device_store = device_store if device_store is not None else DeviceStore()
        # False (`fogar-gw onboard`): always the shared token, so it is what gets tested; the
        # identity still signs, so pairing is detected (and a token issued is still stored).
        self._use_device_token = use_device_token
        # Updated in place (main.py shares it with /system/state); never replaced.
        self.access = access if access is not None else OrchestratorAccess()
        self._pairing_logged: str | None = None  # last pending request logged at WARNING
        self._identity_warned = False
        # An IPv6 literal (`::1`) goes in brackets inside the URI, unless it already has them.
        bare_ipv6 = ":" in host and not host.startswith("[")
        scheme = "wss" if tls else "ws"
        # For `media`: the system's certificates, like the WebSocket (httpx would use certifi's).
        self._ssl_context = ssl.create_default_context() if tls else None
        self._uri = f"{scheme}://[{host}]:{port}" if bare_ipv6 else f"{scheme}://{host}:{port}"
        self._token = token
        self._turn_registry = turn_registry
        self._dispatcher = dispatcher
        self._ws: ClientConnection | None = None
        self._listener_task: asyncio.Task | None = None
        self._keepalive_task: asyncio.Task | None = None
        self._connect_lock = asyncio.Lock()
        self._health_futures: dict[str, asyncio.Future] = {}
        # `chat.send` waiting for their ack (send()): failed at once when the connection drops.
        self._send_futures: dict[str, asyncio.Future] = {}
        self.gateway_info: GatewayInfo | None = None
        # Called only on unexpected disconnect (not on clean close()).
        # Set by ReconnectingOrchestrator after wrapping this client.
        self.on_disconnect: Callable[[], None] | None = None

    async def connect(self) -> GatewayInfo:
        pin_websockets_logging()  # `websockets` a DEBUG volcaría el `connect` con el token
        async with self._connect_lock:
            await self._cancel_and_close()
            try:
                return await self._do_connect()
            except (OrchestratorPairingRequired, OrchestratorDeviceIdentityRequired):
                raise  # access already says pending / identity_required
            except BaseException:
                self.access.reset()  # no connection now: no stale admin/paired/pending
                raise

    async def _do_connect(self) -> GatewayInfo:
        """One handshake; while OpenClaw is still starting its sidecars, another on a new
        socket after each retryAfterMs, each wait capped at what is left of
        _STARTUP_RETRY_BUDGET_S and no attempt once it is spent."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _STARTUP_RETRY_BUDGET_S
        retries = 0
        skip_device_token = False
        while True:
            try:
                return await self._connect_once(skip_device_token)
            except _DeviceTokenRejected:
                if skip_device_token:  # cannot happen (no device token sent): never loop
                    raise OrchestratorRejectedError() from None
                skip_device_token = True  # once, on a new socket, with the shared token
                continue
            except _StartupPending as e:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    logger.warning(
                        "OpenClaw rejected the handshake (code=UNAVAILABLE): still starting, %.0fs retry budget spent",
                        _STARTUP_RETRY_BUDGET_S,
                    )
                    raise OrchestratorStartingError() from None
                wait_s = min(e.wait_s, remaining)
                logger.log(
                    logging.DEBUG if retries else logging.INFO,  # one INFO per connect(), not per retry
                    "OpenClaw is starting (startup-sidecars): new handshake in %.0f ms",
                    wait_s * 1000,
                )
                retries += 1
                await asyncio.sleep(wait_s)  # the failed attempt already closed its socket

    async def _connect_once(self, skip_device_token: bool = False) -> GatewayInfo:
        # Last roster known from a previous connect, kept as fallback if agents.list
        # fails on this one (#151). Captured before gateway_info is rebuilt below.
        previous_agents = list(self.gateway_info.agents) if self.gateway_info else []
        limit = _frame_limit(self.gateway_info.max_payload if self.gateway_info else None)
        self._ws = await websockets.connect(self._uri, max_size=limit, proxy=None)
        ok = False
        try:
            raw = await asyncio.wait_for(self._ws.recv(), timeout=15.0)
            frame = self._parse_handshake_frame(raw)
            if frame.get("event") != "connect.challenge":
                raise OrchestratorHandshakeError()

            plan = await self._plan_auth(frame.get("payload"), skip_device_token)
            req_id = str(uuid.uuid4())
            connect = frames.connect_backend(
                req_id,
                plan.token,
                scopes=plan.scopes,
                device=plan.device,
                device_token=plan.method == "device_token",
            )
            await self._ws.send(json.dumps(connect))

            raw = await asyncio.wait_for(self._ws.recv(), timeout=30.0)
            hello = self._parse_handshake_frame(raw)
            if not hello.get("ok"):
                error = hello.get("error")
                wait_s = _startup_retry_after_s(error)
                if wait_s is not None:
                    raise _StartupPending(wait_s)
                rejected = hello.get("type") == "res" and hello.get("ok") is False
                details = error.get("details") if isinstance(error, dict) else None
                detail_code = _safe_error_code(details)
                if rejected and plan.method == "device_token" and detail_code in _DEVICE_TOKEN_REJECTED:
                    await self._forget_device_token(detail_code, plan.token)
                    raise _DeviceTokenRejected()
                if rejected and detail_code in _IDENTITY_REQUIRED and plan.device is None:
                    cause = plan.identity_error or "challenge_without_nonce"
                    self._mark_identity_required(cause, detail_code)
                    raise OrchestratorDeviceIdentityRequired(cause)
                if rejected and detail_code == _PAIRING_REQUIRED:
                    request_id = _pairing_request_id(details)
                    self._mark_pairing_pending(request_id, plan, details)
                    raise OrchestratorPairingRequired(request_id, plan.method)
                logger.warning(
                    "OpenClaw rejected the handshake (code=%s, detail=%s)",
                    _safe_error_code(error),
                    detail_code,
                )
                if rejected:
                    raise OrchestratorRejectedError()  # a real `ok:false` answer to `connect`
                raise OrchestratorHandshakeError()  # an event, or a `res` without ok:false
            hello_payload = hello.get("payload") or {}
            if not isinstance(hello_payload, dict):
                raise OrchestratorHandshakeError()
            self.gateway_info = GatewayInfo.from_hello_ok(hello_payload)
            self._log_hello(hello_payload)
            await self._accept_hello(hello_payload, plan)
            self._apply_frame_limit(self.gateway_info.max_payload, limit)

            agents_req_id = str(uuid.uuid4())
            await self._ws.send(json.dumps(frames.agents_list(agents_req_id)))
            agents_res = await self._recv_matching(agents_req_id, timeout=10.0)
            # A malformed payload counts as `ok:false` (B-1): keep the last roster.
            if not (
                agents_res.get("ok")
                and self.gateway_info.update_agents_from_list(agents_res.get("payload"))
            ):
                # Only the short code, never OpenClaw's error text (#228).
                logger.warning(
                    "agents.list failed at connect (code=%s)",
                    _safe_error_code(agents_res.get("error")) if not agents_res.get("ok") else "malformed",
                )
                if previous_agents:
                    # Wiping the roster would make has_agent() reject every named
                    # agent with 1008 until the next successful agents.list (#151).
                    self.gateway_info.agents = previous_agents
                    logger.warning(
                        f"keeping last known agent roster ({len(previous_agents)} agents)"
                    )

            default_agent = settings.DEFAULT_AGENT
            if default_agent and self.gateway_info.agents and default_agent not in self.gateway_info.agents:
                # #245: un DEFAULT_AGENT mal puesto no impide arrancar; los turnos que lo usen fallarán.
                logger.warning("DEFAULT_AGENT=%s is not in OpenClaw's agent roster", default_agent)

            sub_id = str(uuid.uuid4())
            await self._ws.send(json.dumps(frames.sessions_subscribe(sub_id)))
            sub_ack = await asyncio.wait_for(self._ws.recv(), timeout=10.0)  # noqa: F841

            self._listener_task = asyncio.create_task(self._listen())
            self._keepalive_task = asyncio.create_task(self._keepalive_loop())
            logger.info(
                f"OpenClawClient connected → {self._uri} "
                f"(tick {self.gateway_info.tick_interval_ms}ms, "
                f"default_agent={self.gateway_info.default_agent_id})"
            )
            ok = True
            return self.gateway_info
        finally:
            # También si cancelan connect() (#221): el socket abierto no se queda sin dueño.
            if not ok and self._ws is not None:
                try:
                    await self._ws.close()
                except Exception as e:  # noqa: BLE001 — limpieza tras un connect fallido
                    logger.debug("OpenClaw: cierre del socket tras connect fallido (%s)", describe_error(e))
                self._ws = None

    # ── Device identity and auth (docs/openclaw-protocol.md, «2026-11-13») ──

    async def _plan_auth(self, challenge: object, skip_device_token: bool) -> _AuthPlan:
        """Credential for this `connect`: the stored device token of this OpenClaw `host:port`
        (with its stored scopes, like the reference client), else the shared token. With a
        challenge nonce (every real OpenClaw), the device block signs the v3 payload; without
        one (an old or fake server) the connect goes without device identity. One file read
        per connect, off the event loop."""
        payload = challenge if isinstance(challenge, dict) else {}
        nonce = payload.get("nonce")
        nonce = nonce.strip() if isinstance(nonce, str) else ""
        identity: DeviceIdentity | None = None
        stored: StoredDeviceToken | None = None
        identity_error: IdentityError | None = None
        if nonce:
            loaded = await self._load_identity()
            if loaded is None:
                identity_error = "identity_file_invalid"
            else:
                identity, stored = loaded
        else:
            identity_error = "challenge_without_nonce"
        if skip_device_token or not self._use_device_token:
            stored = None
        if stored is not None:
            scopes = list(stored.scopes or frames.OPERATOR_SCOPES)
            plan = _AuthPlan("device_token", stored.token, scopes, identity, stored)
        else:
            plan = _AuthPlan("shared_token", self._token, list(frames.OPERATOR_SCOPES), identity)
        plan.identity_error = identity_error
        if identity is None:
            return plan
        ts = payload.get("ts")
        # Like the reference client: the challenge's `ts` (a safe integer), else the clock.
        signed_at = int(time.time() * 1000)
        if isinstance(ts, int) and not isinstance(ts, bool) and 0 <= ts < 2**53:
            signed_at = ts
        signature = identity.sign(
            build_auth_payload_v3(
                device_id=identity.device_id,
                client_id=frames.CLIENT_ID,
                client_mode=frames.CLIENT_MODE,
                role=frames.ROLE,
                scopes=plan.scopes,
                signed_at_ms=signed_at,
                token=plan.token,
                nonce=nonce,
                platform=frames.CLIENT_PLATFORM,
            )
        )
        plan.device = {
            "id": identity.device_id,
            "publicKey": identity.public_key,
            "signature": signature,
            "signedAt": signed_at,
            "nonce": nonce,
        }
        return plan

    async def _load_identity(self) -> tuple[DeviceIdentity, StoredDeviceToken | None] | None:
        """The install's identity (created on first use) and the device token stored for this
        OpenClaw, in one read on a worker thread. If the file is unusable the connect goes
        without device identity (enough on the same host) and says so once."""
        try:
            identity, stored = await asyncio.to_thread(self._device_store.load_for, self._gateway)
        except (DeviceFileError, OSError) as e:
            if not self._identity_warned:
                self._identity_warned = True
                logger.warning(
                    "OpenClaw: sin identidad de dispositivo (%s en %s); solo vale con OpenClaw en "
                    "esta misma máquina. Revísalo con `fogar-gw doctor`.",
                    describe_error(e),
                    self._device_store.path,
                )
            return None
        self._identity_warned = False
        self.access.device_id = identity.device_id
        return identity, stored

    async def _forget_device_token(self, detail_code: str, token: str) -> None:
        logger.warning(
            "OpenClaw rechazó el token de dispositivo (detail=%s): se borra y se reintenta con "
            "el token compartido",
            detail_code,
        )
        try:
            await asyncio.to_thread(self._device_store.clear_token, self._gateway, token)
        except (DeviceFileError, OSError) as e:
            logger.warning(
                "OpenClaw: no se pudo borrar el token de dispositivo (%s)", describe_error(e)
            )

    def _mark_pairing_pending(
        self, request_id: str | None, plan: _AuthPlan, details: object
    ) -> None:
        """Once per pending request at WARNING (the approval command); every retry at DEBUG."""
        self.access.reset()
        self.access.pairing = "pending"
        self.access.pairing_request_id = request_id
        device = plan.identity.device_id[:12] if plan.identity else "?"
        next_step = details.get("recommendedNextStep") if isinstance(details, dict) else None
        if self._pairing_logged != (request_id or "?"):
            self._pairing_logged = request_id or "?"
            logger.warning(
                "OpenClaw espera que apruebes este gateway como dispositivo (petición %s, "
                "device=%s). En la máquina de OpenClaw: `%s`. El gateway reintenta solo.",
                request_id or "?",
                device,
                approve_command(request_id),
            )
        logger.debug(
            "OpenClaw: emparejamiento pendiente (next=%s)",
            next_step if isinstance(next_step, str) and _REQUEST_ID_RE.fullmatch(next_step) else None,
        )

    def _mark_identity_required(self, cause: IdentityError, detail_code: str) -> None:
        """OpenClaw wants a device proof this connect could not carry: the real cause, once per
        cause at WARNING, never an approval command (there is nothing to approve)."""
        self.access.reset()
        self.access.pairing = "identity_required"
        self.access.identity_error = cause
        if self._pairing_logged != cause:
            self._pairing_logged = cause
            why = (
                f"el fichero de identidad {self._device_store.path} no vale o no se puede crear"
                if cause == "identity_file_invalid"
                else "el reto de OpenClaw no trae nonce que firmar"
            )
            logger.warning(
                "OpenClaw exige identidad de dispositivo (detail=%s) y el gateway no puede "
                "mandarla: %s. Revísalo con `fogar-gw doctor`.",
                detail_code,
                why,
            )

    async def _accept_hello(self, payload: dict, plan: _AuthPlan) -> None:
        """Persist `hello-ok.auth.deviceToken` (`DeviceStore.accept_token`: new or different →
        saved; the same one keeps its stored scopes unless hello-ok announces broader ones)
        and publish the access this connection got. A failed write is logged: the connection
        still works."""
        auth = payload.get("auth")
        token = auth.get("deviceToken") if isinstance(auth, dict) else None
        token = token.strip() if isinstance(token, str) else ""
        scopes = self.gateway_info.scopes if self.gateway_info else None
        paired = plan.method == "device_token"
        if plan.identity is not None and token and len(token) <= 4096:
            paired = True
            try:
                update = await asyncio.to_thread(
                    self._device_store.accept_token, self._gateway, token, scopes
                )
                if update != "unchanged":
                    logger.info(
                        "OpenClaw: token de dispositivo %s (device=%s, fp=%s, scopes=%s)",
                        "guardado" if update == "saved" else "con permisos ampliados",
                        plan.identity.device_id[:12],
                        fingerprint_key(token),
                        ",".join(scopes) if scopes is not None else "desconocidos",
                    )
            except (DeviceFileError, OSError) as e:
                logger.warning(
                    "OpenClaw: no se pudo guardar el token de dispositivo (%s)", describe_error(e)
                )
        self._pairing_logged = None
        self.access.reset()
        self.access.scopes = list(scopes) if scopes is not None else None
        self.access.auth_method = plan.method
        self.access.pairing = "paired" if paired else "not_required"
        logger.info(
            "OpenClaw: acceso %s (auth=%s, pairing=%s)",
            "permisos desconocidos" if scopes is None else ",".join(scopes) or "sin permisos",
            plan.method,
            self.access.pairing,
        )

    @staticmethod
    def _parse_handshake_frame(raw: str | bytes) -> dict:
        """A handshake frame that is not a JSON object is a handshake failure with a
        stable reason, never a stray AttributeError/JSONDecodeError (#228)."""
        try:
            frame = _loads_frame(raw)
        except ValueError:
            raise OrchestratorHandshakeError() from None
        if not isinstance(frame, dict):
            raise OrchestratorHandshakeError()
        return frame

    @staticmethod
    def _log_hello(payload: dict) -> None:
        """Once per connection: server/protocol version announced by hello-ok (G-48),
        only the fields that actually came. Makes protocol drift visible."""
        server = payload.get("server")
        version = server.get("version") if isinstance(server, dict) else None
        protocol = payload.get("protocol")
        parts = []
        if version is not None:
            parts.append(f"server_version={_log_safe(version)}")
        if protocol is not None:
            parts.append(f"protocol={_log_safe(protocol)}")
        logger.info("OpenClaw hello-ok: %s", " ".join(parts) or "no version info")

    def _apply_frame_limit(self, announced: int, current: int) -> None:
        """Align the live socket's inbound limit with hello-ok's maxPayload (G-05)."""
        wanted = _frame_limit(announced)
        if wanted == current:
            return
        protocol = getattr(self._ws, "protocol", None)
        if protocol is not None and hasattr(protocol, "max_message_size"):
            protocol.max_message_size = wanted

    async def _recv_matching(self, req_id: str, timeout: float) -> dict:
        """Read frames until the res matching req_id arrives, ignoring any
        unrelated event frames that may interleave before it (only used
        during connect(), before _listen() starts routing frames)."""
        ws = self._ws
        if ws is None:
            raise ConnectionError("not connected")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError(f"No response for req_id={req_id} within {timeout}s")
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            try:
                frame = _loads_frame(raw)
            except ValueError:  # p. ej. un evento ajeno con clave sucia (B-r5-1): se ignora
                continue
            if frame.get("id") == req_id:
                return frame

    async def close(self) -> None:
        try:
            await self._cancel_and_close()
        finally:
            self.access.reset()

    async def _cancel_and_close(self) -> None:
        """Teardown used by close() and by connect() before it establishes a new
        connection — cancelling the old listener before the new socket exists prevents
        it from ever racing the new handshake for frames (issue #103).

        G-52 (#221): Teardown finishes every step even if the caller (e.g. the
        background reconnect task) is cancelled meanwhile, then re-raises that
        cancellation; failures of the old tasks go to DEBUG with their type. The 12 s
        socket step sits above websockets' close_timeout (10 s).
        """
        async with Teardown("OpenClaw close") as td:
            await td.cancel(self._keepalive_task, "keepalive", timeout=2.0)
            await td.cancel(self._listener_task, "listener", timeout=2.0)
            self._keepalive_task = None
            self._listener_task = None
            if self._ws:
                await td.step(self._ws.close(), "cierre del socket", timeout=12.0)
                self._ws = None

    async def ping(self) -> bool:
        if not self._ws:
            return False
        req_id = str(uuid.uuid4())
        try:
            loop = asyncio.get_running_loop()
            fut: asyncio.Future = loop.create_future()
            self._health_futures[req_id] = fut
            await self._ws.send(json.dumps(frames.health(req_id)))
            res = await asyncio.wait_for(fut, timeout=5.0)
            return res.get("ok", False)
        except Exception as e:  # noqa: BLE001 — frontera: un ping fallido es `False`
            logger.debug("ping failed (%s)", describe_error(e))
            return False
        finally:
            self._health_futures.pop(req_id, None)  # también si cancelan el ping

    async def request(self, method: str, params: dict, timeout: float = 10.0) -> dict:
        """A read request (READ_METHODS), Fogar plugin (PLUGIN_METHODS), approvals
        (APPROVAL_METHODS), groups (GROUP_METHODS), titles (TITLE_METHODS) or a person's own agent
        (AGENT_METHODS) request, and its
        `payload`. Its answer is collected by id, like ping()'s, without going through the
        dispatcher.

        Raises:
            ValueError: `method` is not allowed (a programming error).
            OrchestratorRequestError: with a stable code; never OpenClaw's text.
        """
        if method not in _REQUEST_METHODS:
            raise ValueError(f"method not allowed: {method}")
        if method == "sessions.patch" and (
            frozenset(params) not in PATCH_SHAPES or params.get("archived", False) is not False
        ):
            raise ValueError("sessions.patch only takes a group, an automatic title or a restore")
        if method == "sessions.delete" and not (
            set(params) == {"key", "purge", "expectedSessionId"}
            and params["purge"] is True
            and all(isinstance(params[k], str) and params[k] for k in ("key", "expectedSessionId"))
        ):
            raise ValueError("sessions.delete only purges one session, by key and sessionId")
        if method == "agents.delete" and not (
            set(params) == {"agentId", "deleteFiles"} and params["deleteFiles"] is True
            and isinstance(params["agentId"], str) and re.fullmatch(AGENT_ID_PATTERN, params["agentId"])
        ):
            raise ValueError("agents.delete only erases one agent with its files")
        if method == "sessions.title.prepare" and frozenset(params) != TITLE_PREPARE_KEYS:
            raise ValueError("sessions.title.prepare only takes agentId and message")
        if method == "config.patch" and not valid_patch(params):
            raise ValueError("config.patch only takes the changes of closed_agents")
        if method in ("sessions.create", "tools.effective"):
            key = "key" if method == "sessions.create" else "sessionKey"
            if params != {"agentId": (agent := params.get("agentId")), key: check_session_key(str(agent))}:
                raise ValueError(f"{method} only takes the agent's check session")
        if not self._ws:
            raise OrchestratorRequestError(ORCHESTRATOR_UNAVAILABLE_ERROR, sent=False)
        req_id = str(uuid.uuid4())
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._health_futures[req_id] = fut
        started = time.monotonic()
        try:
            await self._ws.send(json.dumps(frames.request(method, req_id, params)))
            try:
                res = await asyncio.wait_for(fut, timeout=timeout)
            except TimeoutError:
                # Solo esto es `timed_out`: venció la espera con la conexión viva (un
                # `TimeoutError` de `send` cae en el `except Exception` de abajo).
                logger.warning("OpenClaw %s failed (TimeoutError)", method)
                raise OrchestratorRequestError(
                    ORCHESTRATOR_UNAVAILABLE_ERROR, timed_out=True
                ) from None
        except OrchestratorRequestError:
            raise
        except OrchestratorError:
            # La conexión cayó con la petición en vuelo (`_listen` la cierra): su código.
            logger.warning("OpenClaw %s failed (%s)", method, ORCHESTRATOR_DISCONNECTED_ERROR)
            raise OrchestratorRequestError(ORCHESTRATOR_DISCONNECTED_ERROR) from None
        except Exception as e:  # noqa: BLE001 — frontera: sin respuesta, un código estable
            logger.warning("OpenClaw %s failed (%s)", method, type(e).__name__)
            raise OrchestratorRequestError(ORCHESTRATOR_UNAVAILABLE_ERROR) from None
        finally:
            self._health_futures.pop(req_id, None)  # también si cancelan la petición
            elapsed = time.monotonic() - started
            if method in READ_METHODS and elapsed >= SLOW_READ_S:
                logger.info("OpenClaw %s was slow (%d ms)", method, round(elapsed * 1000))
        if not res.get("ok"):
            error = res.get("error")
            code = _safe_error_code(error)
            details = error.get("details") if isinstance(error, dict) else None
            reason = details.get("reason") if isinstance(details, dict) else None
            if method == "artifacts.download" and isinstance(details, dict):
                reason = details.get("type") or details.get("code")
            logger.warning("OpenClaw rejected %s (code=%s)", method, code)
            raise OrchestratorRequestError(
                ORCHESTRATOR_ERROR, upstream_code=code, reason=_safe_error_code({"code": reason})
            )
        payload = res.get("payload")
        return payload if isinstance(payload, dict) else {}

    async def media(self, source: str, session_key: str, message_id: str) -> bytes | None:
        """The file OpenClaw keeps as `source` (`media://inbound/…`, always from its own history);
        None if it is gone. OpenClaw does not check who asks: the route does. Read whole, up to
        MEDIA_MAX_BYTES.

        Raises:
            OrchestratorRequestError: a stable code; never the source (it carries the file's name).
        """
        return await self._read_file(
            f"{self._http_base()}/__openclaw__/assistant-media",
            params={"source": source, "sessionKey": session_key, "messageId": message_id},
            headers={"Authorization": f"Bearer {self._token}"},
        )

    async def artifact(self, artifact_id: str, session_key: str) -> bytes:
        """A file of a reply, by the `artifactId` of its block in OpenClaw's own history. OpenClaw answers
        with an address of its own that carries a short-lived permission: only that origin is asked, with
        no redirects and without the gateway's token, and the address goes nowhere else.

        Raises:
            OrchestratorRequestError: a stable code, also `attachment_deleted`, `attachment_expired`,
                `attachment_not_allowed` and `attachment_too_large`; never the address.
        """
        try:
            answer = await self.request(
                "artifacts.download", {"sessionKey": session_key, "artifactId": artifact_id}
            )
        except OrchestratorRequestError as e:
            code = _ARTIFACT_REFUSALS.get(e.reason or "")
            if e.reason == "unspecified" and e.upstream_code == "INVALID_REQUEST":
                code = NOT_ALLOWED
            if code is None:
                raise
            raise OrchestratorRequestError(code) from None
        path = answer.get("url")
        base = httpx.URL(self._http_base())
        try:
            url = base.join(path) if isinstance(path, str) and path.startswith("/") else None
        except httpx.InvalidURL:
            url = None
        if url is None or (
            (url.scheme, url.host, url.port, url.userinfo) != (base.scheme, base.host, base.port, base.userinfo)
        ):
            logger.warning("OpenClaw gave an address for a file that is not its own")
            raise OrchestratorRequestError(NOT_ALLOWED)
        data = await self._read_file(url)
        if data is None:
            raise OrchestratorRequestError("attachment_deleted")
        return data

    def _http_base(self) -> str:
        return self._uri.replace("ws", "http", 1)  # ws:// → http://, wss:// → https://

    async def _read_file(self, url: httpx.URL | str, **request: Any) -> bytes | None:
        """Whole, counting as it comes and never over MEDIA_MAX_BYTES; None if it is gone."""
        try:
            async with (
                asyncio.timeout(_MEDIA_TIMEOUT_S),
                httpx.AsyncClient(
                    trust_env=False,
                    headers={"Accept-Encoding": "identity"},  # what is counted is what is kept
                    verify=self._ssl_context or False,  # without TLS there is nothing to verify
                ) as http,
                http.stream("GET", url, **request) as response,
            ):
                if response.status_code in (404, 410):
                    return None
                # HTML: the Control UI's page, not the file (a `basePath` of its own).
                if response.status_code != 200 or "text/html" in response.headers.get("content-type", ""):
                    logger.warning("OpenClaw refused a file (status=%s)", response.status_code)
                    raise OrchestratorRequestError(ORCHESTRATOR_ERROR)
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    logger.warning("OpenClaw sent a file compressed, which was not asked for")
                    raise OrchestratorRequestError(ORCHESTRATOR_ERROR)
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MEDIA_MAX_BYTES:
                        logger.warning("OpenClaw file over %d bytes", MEDIA_MAX_BYTES)
                        raise OrchestratorRequestError(TOO_LARGE)
                return bytes(body)
        except (TimeoutError, httpx.HTTPError, OSError) as e:
            logger.warning("OpenClaw file not read (%s)", type(e).__name__)
            raise OrchestratorRequestError(ORCHESTRATOR_UNAVAILABLE_ERROR) from None

    async def send(
        self, text: str, session_key: str, *, queue_mode: str | None = None,
        attachments: Sequence[Attachment] = (),
    ) -> str:
        """`chat.send` and its ack: the run's `runId` (5.0, #406). The run's frames reach the
        conversation's channel through the dispatcher; this only waits for the ack, never for
        the reply. `queue_mode` goes as `queueMode` only when given (no caller passes it).

        Raises:
            OrchestratorError: a stable code: `orchestrator_unavailable` (not connected),
                `orchestrator_send_failed` (the frame could not be written),
                `message_too_large` (over OpenClaw's `maxPayload`, not sent),
                `orchestrator_disconnected` (the connection dropped before the ack),
                `turn_timeout` (no ack in TURN_TIMEOUT_S) or `orchestrator_error` (OpenClaw
                refused it, or acked without a runId). Never OpenClaw's own text.
        """
        ws = self._ws
        if ws is None:
            raise OrchestratorError(ORCHESTRATOR_UNAVAILABLE_ERROR)
        req_id = str(uuid.uuid4())
        ack: asyncio.Future = asyncio.get_running_loop().create_future()
        self._send_futures[req_id] = ack
        idempotency_key = str(uuid.uuid4())
        try:
            raw = json.dumps(frames.chat_send(
                req_id, session_key, text, idempotency_key, queue_mode=queue_mode,
                attachments=attachments,
            ))  # ASCII: its length is its size
            limit = self.gateway_info.max_payload if self.gateway_info else _DEFAULT_MAX_PAYLOAD
            if isinstance(limit, int) and len(raw) > limit:
                # OpenClaw would close the socket every conversation shares (1009).
                logger.warning("chat.send not sent: %d bytes, OpenClaw takes %s", len(raw), limit)
                raise OrchestratorError(MESSAGE_TOO_LARGE_ERROR)
            try:
                await ws.send(raw)
            except Exception as e:  # noqa: BLE001 — frontera: el envío cede orchestrator_send_failed
                logger.warning("chat.send failed (%s)", type(e).__name__)
                logger.debug("chat.send traceback (no message): %s", _traceback_no_message(e))
                raise OrchestratorError(ORCHESTRATOR_SEND_FAILED_ERROR) from None
            try:
                res = await asyncio.wait_for(ack, timeout=settings.TURN_TIMEOUT_S)
            except TimeoutError:
                logger.warning("chat.send: no ack in TURN_TIMEOUT_S=%ss", settings.TURN_TIMEOUT_S)
                # OpenClaw pudo aceptarlo igualmente; en `chat.send` su runId es la
                # idempotencyKey: se entierra (#285; nunca llega como push) y se aborta.
                self._turn_registry.abort_run(idempotency_key)
                await self.abort_run(session_key, idempotency_key)
                raise OrchestratorError("turn_timeout") from None
        finally:
            self._send_futures.pop(req_id, None)
        if not isinstance(res, dict) or not res.get("ok"):
            error = res.get("error") if isinstance(res, dict) else None
            logger.warning(
                "OpenClaw rejected the turn (code=%s, %s)", _safe_error_code(error), ORCHESTRATOR_ERROR
            )
            details = error.get("details") if isinstance(error, dict) else None
            raise OrchestratorError(ORCHESTRATOR_ERROR, _safe_error_code(details))
        payload = res.get("payload")
        run_id = payload.get("runId") if isinstance(payload, dict) else None
        if not isinstance(run_id, str) or not run_id:
            logger.warning("chat.send acked without a runId (%s)", ORCHESTRATOR_ERROR)
            raise OrchestratorError(ORCHESTRATOR_ERROR)
        return run_id

    async def abort_run(self, session_key: str, run_id: str, timeout: float = 1.0) -> None:
        """`chat.abort` of one run (`runId`): only that one, a queued one too; the others on
        the key go on. The caller tombstones the run first (#285), so its `aborted` is dropped
        by the dispatcher. The answer's `runIds` are tombstoned too. Never raises an
        Exception."""
        ws = self._ws
        if ws is None:
            return
        req_id = str(uuid.uuid4())
        res: asyncio.Future = asyncio.get_running_loop().create_future()
        self._health_futures[req_id] = res
        try:
            await ws.send(json.dumps(frames.chat_abort(req_id, session_key, run_id)))
            answer = await asyncio.wait_for(res, timeout=timeout)
            if answer.get("ok"):
                self._turn_registry.note_abort_result(answer.get("payload"))
        except Exception as e:  # noqa: BLE001 — frontera: el abort es best-effort
            logger.debug("chat.abort of a run failed (%s)", describe_error(e))
        finally:
            self._health_futures.pop(req_id, None)

    async def _listen(self) -> None:
        try:
            if self._ws is None:
                raise ConnectionError("not connected")
            async for raw in self._ws:
                # One bad frame must never take the multiplexed connection (and every
                # session on it) down: drop it, log only the reason, never the content.
                try:
                    await self._handle_raw_frame(raw)
                except Exception as e:  # noqa: BLE001 — frontera: un frame malo no tumba la conexión
                    logger.warning("dropping malformed OpenClaw frame (%s)", type(e).__name__)
                    logger.debug("malformed frame traceback (no message): %s", _traceback_no_message(e))
        except ConnectionClosed as e:
            # Only the numeric close codes (never the reason text): the 1009 "too big"
            # case used to be diagnosable from the message, keep it diagnosable.
            logger.error(
                "_listen: OpenClaw connection closed (%s, rcvd=%s, sent=%s)",
                type(e).__name__,
                e.rcvd.code if e.rcvd else None,
                e.sent.code if e.sent else None,
            )
        except Exception as e:  # noqa: BLE001 — frontera: la caída se avisa con on_disconnect
            logger.error("_listen error (%s)", type(e).__name__)
            logger.debug("_listen error traceback (no message): %s", _traceback_no_message(e))
        finally:
            # Single teardown for every way out (clean close 1000, error, cancel; G-04): a
            # `chat.send` still waiting for its ack, and every run a channel still waits for
            # (/v1's too, 5.0 PR 2b.3), will never hear from this connection again. Stable
            # message: no raw exception text.
            for ack in self._send_futures.values():
                if not ack.done():
                    ack.set_exception(OrchestratorError(ORCHESTRATOR_DISCONNECTED_ERROR))
            self._send_futures.clear()
            # Y una petición (`request()`, `ping()`) en vuelo: sin esto una espera larga del
            # plugin (`fogar.nextCall`, #480) colgaría hasta su plazo de 60 s.
            for waiting in self._health_futures.values():
                if not waiting.done():
                    waiting.set_exception(OrchestratorError(ORCHESTRATOR_DISCONNECTED_ERROR))
            self._dispatcher.connection_lost(ORCHESTRATOR_DISCONNECTED_ERROR)
            self.access.reset()  # the connection is gone: its access no longer applies
        # A cancellation (clean close()/reconnect) propagates from the `finally` above and
        # never gets here: on_disconnect would wrongly start the reconnect loop (#103).
        if self.on_disconnect:
            try:
                self.on_disconnect()
            except Exception as e:  # noqa: BLE001 — frontera: hook del wrapper, la tarea no lo recoge
                logger.warning("on_disconnect hook failed (%s)", describe_error(e))
                logger.debug("on_disconnect traceback (no message): %s", traceback_no_message(e))

    async def _handle_raw_frame(self, raw: str | bytes) -> None:
        frame = _loads_frame(raw)
        if not isinstance(frame, dict):
            raise TypeError("frame is not an object")
        fid = frame.get("id", "")
        if fid in self._health_futures or fid in self._send_futures:
            fut = self._health_futures.pop(fid, None) or self._send_futures.pop(fid)
            if not fut.done():
                fut.set_result(frame)
            return
        await self._dispatcher.dispatch(frame)

    def _keepalive_interval(self) -> float:
        """Seconds between keepalive pings: 80% of the server's tick, never below
        _MIN_KEEPALIVE_S (issue #135 — tickIntervalMs=0 used to spin the loop)."""
        if not self.gateway_info:
            return _DEFAULT_KEEPALIVE_S
        return max(self.gateway_info.tick_interval_ms * 0.8 / 1000, _MIN_KEEPALIVE_S)

    async def _keepalive_loop(self) -> None:
        interval = self._keepalive_interval()
        while True:
            await asyncio.sleep(interval)
            if self._ws:
                await self.ping()
