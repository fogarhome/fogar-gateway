from collections.abc import Sequence

from fogar_gateway.services.attachments import Attachment
from fogar_gateway.services.openclaw.models import ADMIN_SCOPE


def _req(method: str, req_id: str, params: dict) -> dict:
    return {"type": "req", "id": req_id, "method": method, "params": params}


# ── Conexión ──────────────────────────────────────────────────────

# Lo que el gateway declara en `connect`; la firma del dispositivo (payload v3) usa los mismos
# valores. `gateway-client`/`backend` es también el valor por defecto del cliente de referencia
# de OpenClaw (`@openclaw/gateway-client`): docs/openclaw-protocol.md, «2026-11-13».
CLIENT_ID = "gateway-client"
CLIENT_MODE = "backend"
CLIENT_PLATFORM = "linux"
ROLE = "operator"
# Ningún método de admin se usa todavía (M19): se piden para tenerlos al emparejar.
OPERATOR_SCOPES = ("operator.read", "operator.write", ADMIN_SCOPE)


def connect_backend(
    req_id: str,
    token: str,
    *,
    scopes: tuple[str, ...] | list[str] = OPERATOR_SCOPES,
    device: dict | None = None,
    device_token: bool = False,
) -> dict:
    """`token` es el token compartido o, con `device_token=True`, el token de dispositivo, que
    entonces va en `auth.token` y en `auth.deviceToken`, como el cliente de referencia
    (`buildGatewayConnectAuth`). `device`: `{id, publicKey, signature, signedAt, nonce}`."""
    auth = {"token": token, "deviceToken": token} if device_token else {"token": token}
    params: dict = {
        "minProtocol": 3,
        "maxProtocol": 4,
        "client": {
            "id": CLIENT_ID,
            "displayName": "fogar-gateway",
            "version": "1.0.0",
            "platform": CLIENT_PLATFORM,
            "mode": CLIENT_MODE,
        },
        "role": ROLE,
        "scopes": list(scopes),
        # Without it, OpenClaw 2026.12 hands approvals to nobody and blocks the call on the spot.
        "caps": ["approvals"],
        "auth": auth,
    }
    if device is not None:
        params["device"] = device
    return _req("connect", req_id, params)


def sessions_subscribe(req_id: str) -> dict:
    return _req("sessions.subscribe", req_id, {})


def health(req_id: str) -> dict:
    return _req("health", req_id, {})


# ── Chat ──────────────────────────────────────────────────────────


def chat_send(
    req_id: str,
    session_key: str,
    message: str,
    idempotency_key: str,
    *,
    queue_mode: str | None = None,
    attachments: Sequence[Attachment] = (),
) -> dict:
    """`queue_mode` (`queueMode`, `ChatSendParamsSchema`) only when given (no caller passes it
    today). `followup` worked on its first live try (2026-11-25, docs/openclaw-protocol.md)."""
    params: dict = {
        "sessionKey": session_key,
        "message": message,
        "idempotencyKey": idempotency_key,
    }
    if queue_mode is not None:
        params["queueMode"] = queue_mode
    if attachments:
        params["attachments"] = [a.frame() for a in attachments]
    return _req("chat.send", req_id, params)


def chat_abort(req_id: str, session_key: str, run_id: str) -> dict:
    """Only that run (a queued one too). The gateway never aborts a whole key (5.0, #406):
    that would also take the messages waiting in OpenClaw's queue."""
    return _req("chat.abort", req_id, {"sessionKey": session_key, "runId": run_id})


# ── Lectura (sessions.list, chat.history; M19) y plugin Fogar (#480) ──


def request(method: str, req_id: str, params: dict) -> dict:
    """Una petición de `OpenClawClient.request`: un método de READ_METHODS o de PLUGIN_METHODS
    (`fogar.hello`, `fogar.catalog`, `fogar.nextCall`, `fogar.result`)."""
    return _req(method, req_id, params)


# ── Agentes ───────────────────────────────────────────────────────


def agents_list(req_id: str) -> dict:
    return _req("agents.list", req_id, {})
