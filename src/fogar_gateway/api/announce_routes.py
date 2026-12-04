"""
announce_routes.py
~~~~~~~~~~~~~~~~~~
`POST /home/devices/{device_id}/say` (#471): decir un texto por un aparato del hogar sin pasar por
el agente. Es la acción `notify` de la integración de Home Assistant («la lavadora ha terminado»).

- **Permiso:** `home:announce` (`services/scopes.py`). Solo lo puede tener un aparato del hogar de
  tipo `ha` (como `homeassistant:bridge`), y solo si un administrador se lo concede (código de
  emparejamiento o edición); la máquina puede siempre. Ninguno lo incluye.
- **Destino:** un aparato **del hogar** (nunca el personal de una persona) con una sesión de
  `/ws/stream` abierta que pida `audio` (su `output_mode` del handshake) y con los avisos
  encendidos (`push_enabled`). Si tiene varias, la más reciente que suene.
- **Qué pasa con el texto:** solo voz. Le llega como un aviso sin conversación
  (`TurnController.announce`: `origin: "push"`, `conversation: null`), con el TTS del gateway y la
  voz del aparato. No pasa por OpenClaw ni queda en ninguna conversación.
- **Respuestas** (en este orden; `{"detail": {"code": …}}`, salvo `missing_scope`):
  422 `invalid_params` (+ `field`, `error`), 404 `device_not_found`, 403 `device_not_allowed`,
  409 `push_disabled`, 503 `tts_unavailable` (apagado, o fuera de `CONNECTED` y su sonda
  falla), 409 `device_offline`, 409 `device_no_audio`, 429 `busy` (la sesión ya tiene
  `MAX_PENDING_ANNOUNCEMENTS` avisos sin acabar de sonar),
  202 `{"ok": true}` en cuanto queda en la cola de la sesión (suena detrás del turno que tenga
  abierto). Si el TTS se cae a mitad, ese aviso queda solo en texto.

El texto es de quien llama: nunca va a los logs (solo su longitud).
"""

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlmodel import Session

from fogar_gateway.api.deps import Caller, Principal, current_actor, require, require_scope
from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import DEFAULT_HOME_ID, ClientRecord
from fogar_gateway.services.audit import audit
from fogar_gateway.services.authz import ACTIONS, Actor, Decision
from fogar_gateway.services.reconnection import ConnectionState, describe_error
from fogar_gateway.services.scopes import HOME_ANNOUNCE
from fogar_gateway.services.stats import AnnounceOutcome, gateway_stats
from fogar_gateway.services.turns import MAX_PENDING_ANNOUNCEMENTS

logger = logging.getLogger(__name__)

TEXT_MAX = 1000  # caracteres: un aviso, no un audiolibro
PROBE_S = 5.0  # la sonda del TTS cuando no está CONNECTED
_DEVICE_ID_MAX = 64

router = APIRouter(prefix="/home/devices", tags=["home"])


class _Refused(Exception):
    def __init__(self, status_code: int, outcome: AnnounceOutcome, **extra: str) -> None:
        super().__init__(outcome)
        self.status_code, self.outcome, self.extra = status_code, outcome, extra


def _text(raw: bytes) -> str:
    """El cuerpo `{"text": "…"}`, estricto: nada más, una cadena con algo que decir, como mucho
    `TEXT_MAX` caracteres. Nunca devuelve ni registra el valor."""
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise _Refused(422, "invalid", field="body", error="type") from None
    if not isinstance(body, dict):
        raise _Refused(422, "invalid", field="body", error="type")
    if set(body) - {"text"}:
        raise _Refused(422, "invalid", field="body", error="unknown")
    if "text" not in body:
        raise _Refused(422, "invalid", field="text", error="missing")
    text = body["text"]
    if not isinstance(text, str):
        raise _Refused(422, "invalid", field="text", error="type")
    if not text.strip():
        raise _Refused(422, "invalid", field="text", error="empty")
    if len(text) > TEXT_MAX:
        raise _Refused(422, "invalid", field="text", error="range")
    return text


def _target(device_id: str, home_id: str) -> tuple[bool, bool]:
    """(existe en el hogar y no está retirado, es personal) del aparato. En un hilo."""
    if len(device_id) > _DEVICE_ID_MAX:
        return False, False
    with Session(get_engine()) as session:
        rec = session.get(ClientRecord, device_id)
        if rec is None or rec.retired_at is not None or rec.home_id != home_id:
            return False, False
        return True, rec.user_id is not None


def _push_enabled(device_id: str) -> bool:
    with Session(get_engine()) as session:
        rec = session.get(ClientRecord, device_id)
        return rec is not None and rec.push_enabled


async def _tts_ready(request: Request) -> bool:
    """El TTS del gateway puede hablar ahora: ni apagado (`TTS_PROVIDER=off`) ni caído.

    Fuera de `CONNECTED` se sondea (`probe`, acotado a `PROBE_S`) en vez de rechazar sin más: los
    proveedores solo salen de `RECONNECTING` al volver a conectar, y en una casa sin otro uso de
    la voz un aviso rechazado por el estado no lo sacaría nunca. Un fallo de la sonda es 503."""
    tts = request.app.state.speech.tts
    if tts.name == "off":
        return False
    if tts.state == ConnectionState.CONNECTED:
        return True
    try:
        return bool(await asyncio.wait_for(tts.probe(), timeout=PROBE_S))
    except Exception as e:  # noqa: BLE001 — frontera: una sonda que falla es «TTS no disponible»
        logger.info(f"say: sonda del TTS fallida ({describe_error(e)})")
        return False


def _session_for(request: Request, device_id: str) -> Any:
    """La sesión de `/ws/stream` del aparato que lo dice: la más reciente con `audio`. Lanza
    `device_offline` sin ninguna (ni otra conexión viva) y `device_no_audio` si está conectado pero
    ninguna sesión suya suena."""
    live = [
        b for b in request.app.state.client_registry.for_client(device_id)
        if b.turns.claimed and not b.turns.closing
    ]
    for bridge in reversed(live):
        if bridge.turns.wants_audio:
            return bridge
    presence = getattr(request.app.state, "presence", None)
    connected = bool(live) or (
        presence is not None and presence.connected_since(device_id) is not None
    )
    raise _Refused(409, "device_no_audio" if connected else "device_offline")


@router.post("/{device_id}/say", status_code=status.HTTP_202_ACCEPTED)
async def say(
    device_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(HOME_ANNOUNCE)),
    decision: Decision = Depends(require(ACTIONS["announce.say"])),
    actor: Actor = Depends(current_actor),
) -> dict[str, bool]:
    caller = principal.device.id if isinstance(principal, Caller) else "machine"
    home_id = principal.device.home_id if isinstance(principal, Caller) else DEFAULT_HOME_ID
    text_len = 0
    try:
        text = _text(await request.body())
        text_len = len(text)
        exists, personal = await asyncio.to_thread(_target, device_id, home_id)
        if not exists:
            raise _Refused(404, "device_not_found")
        if personal:
            # El aparato de una persona no suena por orden de una automatización (#471).
            raise _Refused(403, "device_not_allowed")
        if not await asyncio.to_thread(_push_enabled, device_id):
            raise _Refused(409, "push_disabled")
        if not await _tts_ready(request):
            raise _Refused(503, "tts_unavailable")
        bridge = _session_for(request, device_id)
        # Sin await desde `_session_for`: la sesión elegida no se ha cerrado entre medias.
        if not bridge.turns.announce(text):
            if bridge.turns.announcements_pending() >= MAX_PENDING_ANNOUNCEMENTS:
                raise _Refused(429, "busy")
            raise _Refused(409, "device_no_audio")
    except _Refused as refused:
        _finish(caller, device_id, text_len, refused.outcome)
        await _audit_say(actor, decision, device_id, refused.outcome)
        code = "invalid_params" if refused.outcome == "invalid" else refused.outcome
        raise HTTPException(
            status_code=refused.status_code, detail={"code": code, **refused.extra}
        ) from None
    _finish(caller, device_id, text_len, "ok")
    await _audit_say(actor, decision, device_id, "ok")
    return {"ok": True}


async def _audit_say(actor: Actor, decision: Decision, device_id: str, outcome: AnnounceOutcome) -> None:
    """Un aviso habla por un altavoz: queda quien lo mandó, a quién y cómo acabó (nunca el texto)."""
    shown = device_id if len(device_id) <= _DEVICE_ID_MAX else "?"
    await audit(actor, decision, resource_type="device", resource_id=shown, outcome=outcome)


def _finish(caller: str, device_id: str, text_len: int, outcome: AnnounceOutcome) -> None:
    gateway_stats.announcement(outcome)
    shown = device_id if len(device_id) <= _DEVICE_ID_MAX else "?"
    logger.info(
        f"say: client_id={caller} device_id={shown!r} text_len={text_len} outcome={outcome}"
    )
