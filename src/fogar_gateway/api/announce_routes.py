"""
announce_routes.py
~~~~~~~~~~~~~~~~~~
`POST /home/devices/{device_id}/say` (#471): decir un texto por un aparato del hogar sin pasar por
el agente. Es la acción `notify` de la integración de Home Assistant («la lavadora ha terminado») y
el «Decir algo» de la pantalla Casa (#617).

- **Permiso:** `home:announce` (`services/scopes.py`). De los aparatos del hogar, solo uno de tipo
  `ha`, si un administrador se lo concede (código de emparejamiento o edición); el de una persona, si
  lo pidió al entrar y su rol tiene `house.announce`; la máquina, siempre. Ninguno lo incluye.
- **Destino:** un aparato **del hogar** (nunca el personal de una persona) con los avisos encendidos
  (`push_enabled`) y que pueda sonar: por su `/events?audio=1` si lo tiene abierto (como los avisos
  del agente: una tele así ignora los que le llegan por su sesión de voz) o, si no, por su sesión de
  `/ws/stream` con `audio` más reciente.
- **Qué pasa con el texto:** solo voz. Le llega como un aviso sin conversación
  (`DeviceEvents.announce` o `TurnController.announce`: `origin: "push"`, `conversation: null`), con
  el TTS del gateway y la voz del aparato. No pasa por OpenClaw ni queda en ninguna conversación.
- **Respuestas** (en este orden; `{"detail": {"code": …}}`, salvo `missing_scope`):
  422 `invalid_params` (+ `field`, `error`), 404 `device_not_found`, 403 `device_not_allowed`,
  409 `push_disabled`, 503 `tts_unavailable` (apagado, o fuera de `CONNECTED` y su sonda
  falla), 409 `device_offline`, 409 `device_no_audio`, 429 `busy` (ya tiene
  `MAX_PENDING_ANNOUNCEMENTS` avisos sin acabar de sonar),
  202 `{"ok": true}` en cuanto queda en su cola (suena detrás del turno que tenga
  abierto). Si el TTS se cae a mitad, ese aviso queda solo en texto.

El texto es de quien llama: nunca va a los logs (solo su longitud).
"""

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlmodel import Session

from fogar_gateway.api.deps import Caller, Principal, current_actor, gate, require_scope
from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import DEFAULT_HOME_ID, ClientRecord
from fogar_gateway.services.audit import audit
from fogar_gateway.services.authz import Actor, Decision
from fogar_gateway.services.notice_speaker import tts_ready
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
    decision: Decision = gate("announce.say"),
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
            # El aparato de una persona no suena por orden de otro (#471).
            raise _Refused(403, "device_not_allowed")
        if not await asyncio.to_thread(_push_enabled, device_id):
            raise _Refused(409, "push_disabled")
        if not await tts_ready(request.app.state.speech.tts, PROBE_S):
            raise _Refused(503, "tts_unavailable")
        # Sin await desde aquí: el stream o la sesión elegida no se cierra entre medias.
        heard = request.app.state.events.device(device_id)
        if heard is not None and heard.speaks_announcements:
            if not heard.announce(text, request.app.state.speech.tts):
                raise _Refused(429, "busy")
        elif not (bridge := _session_for(request, device_id)).turns.announce(text):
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
