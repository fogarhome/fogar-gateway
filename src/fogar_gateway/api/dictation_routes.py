"""
dictation_routes.py
~~~~~~~~~~~~~~~~~~~
`/speech/dictation` (5.0 5c, #412): un WebSocket solo de dictado, abierto mientras se graba.
Transcribir no inicia ningún turno ni toca ninguna conversación: el cliente enseña el texto y, si
quiere, lo envía con `POST /conversations/{id}/messages`.

1. Handshake `{"protocol": 5, "token": "…"}` (`conversations:write`; usa el STT, que puede costar
   dinero). Mismos cierres que `/ws/stream`: 4000, 4001, 4002, 4003, 4010, 4011, 4900, y 1011 si
   la configuración del aparato es ilegible.
2. Audio en frames binarios (PCM float32 LE mono a 16 kHz, como `/ws/stream`) y
   `{"type": "end"}` al terminar la toma. Llegan `transcription_partial` y `transcription`.
3. After `end`, close 1000 as soon as no phrase is left half-said: a final that arrived before
   `end` is not repeated, and a take without speech closes 1000 with no `transcription`. With
   nothing half-said the route waits up to `SETTLE_S` in case the last audio still gives a final,
   unless the STT says first that none can come (`on_settled`, ElevenLabs). No audio
   for `IDLE_S`, or past `MAX_S`, ends the take as `end` does. STT `off`, or a half-said phrase
   (with a partial, or with audio and no final if the session sends no partials) without its final
   in `FINAL_S`: 4901. An STT failure: 1011. If the STT reported lost or truncated text during
   the take (`on_incomplete`: a reconnect cut a phrase, or a final came with `complete:false`),
   the take runs to its end but closes 4901 instead of 1000: the text may be incomplete (#542).
   After `end`, a final the STT ended by itself (endpointing, silence timeout) is sent but does
   not settle the take: only the final that answers `end` does, else it would close 1000 before
   the last phrase (#599). If that one never comes: 4901 `no_final` as before.
   Every 4901, and the 1011 of an STT failure, is explained: just before it the gateway sends one
   `{"type": "dictation_incomplete", "reason", "text_sent"}` (see `_explain`), so a client never
   shows an empty or cut box without saying why.
4. Un dictado por aparato: uno nuevo cierra el anterior (4901). Retirar, desactivar o rotar la
   clave del aparato lo cierra ya con 4200 (`revoke`, desde `close_client_sessions`). Además, como
   `/ws/stream`, se relee el aparato cada `SESSION_REVALIDATE_INTERVAL_S` (`_watch`): 4200 si ya no
   vale, 4011 si ya no tiene `conversations:write` (sus scopes, su rol o los permisos del rol).

El texto dictado va solo al cliente, nunca a los logs (solo su longitud a DEBUG).
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from fogar_gateway.api.deps import declares
from fogar_gateway.core.config import settings
from fogar_gateway.core.exceptions import ClientInactive, ClientNotFound
from fogar_gateway.models.close_codes import Close, CloseFrame, send_close
from fogar_gateway.models.schemas import CREDENTIAL_MAX_LEN, PROTOCOL_VERSION, Client
from fogar_gateway.services.audit import audit
from fogar_gateway.services.authz import ACTIONS, channel_decision, device_actor
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.scopes import CONVERSATIONS_WRITE
from fogar_gateway.services.speech.ports import SttCallbacks, SttParams
from fogar_gateway.services.vocabulary import note_applied, note_seen, stt_lists

logger = logging.getLogger(__name__)

router = APIRouter()

IDLE_S = 10.0  # sin audio: la toma termina
# Una toma, como mucho. Fogar Desktop corta antes, a los 5 minutos (Sito, 2026-12-22).
MAX_S = 310.0
FINAL_S = 10.0  # tras `end`, lo que se espera a la final de una frase a medias
# Tras `end` sin frase a medias: por si el último audio aún da una final (ElevenLabs lo acorta
# con `on_settled` cuando ya no puede llegar ninguna).
SETTLE_S = 1.5

# Los dictados abiertos, uno por aparato: client_id → cierre con un código (`revoke`).
_live: dict[str, Callable[[CloseFrame, str | None], None]] = {}


def revoke(client_id: str) -> None:
    """Cierra ya (4200) el dictado abierto de un aparato retirado, desactivado o con clave nueva."""
    stop = _live.get(client_id)
    if stop is not None:
        stop(Close.REVOKED, None)


async def _watch(client: Client, stop: Callable[[CloseFrame, str | None], None], trace_id: str) -> None:
    """Como `/ws/stream` y `/ws/ha`: cada `SESSION_REVALIDATE_INTERVAL_S` relee el aparato. Borrado,
    desactivado o con otra clave → 4200; sin `conversations:write` (scopes, rol o permisos del rol de
    ahora) → 4011. Un fallo transitorio se reintenta en el siguiente tick."""
    while True:
        await asyncio.sleep(settings.SESSION_REVALIDATE_INTERVAL_S)
        try:
            current: Client | None = (await db_client.revalidate(client.key_hash))[0]
        except (ClientNotFound, ClientInactive):
            current = None
        except Exception as e:  # noqa: BLE001 — frontera: un fallo transitorio no corta el dictado
            logger.warning(f"[{client.id}] dictado: revalidación fallida ({type(e).__name__})")
            continue
        if current is None or current.id != client.id:
            stop(Close.REVOKED, None)
            return
        actor = device_actor(current, "ws", trace_id)
        decision = channel_decision(actor, _DICTATION, CONVERSATIONS_WRITE)
        if decision.effect != "allow":
            await audit(actor, decision)
            stop(Close.MISSING_SCOPE, None)
            return


async def _explain(websocket: WebSocket, reason: str, text_sent: bool) -> None:
    """The one message that goes right before every 4901 close (and the 1011 of an STT failure),
    so the client can say why.
    `reason`: `phrase_lost` (a reconnect cut a phrase), `phrase_truncated` (a final lost audio),
    `no_final` (a half-said phrase got no final), `speech_off` (no STT), `replaced` (another
    dictation of the device took over), `stt_failed` (the STT failed mid-take, 1011).
    `text_sent`: some `transcription` went out in this take.

    A take can have several causes; only one reason is sent. Precedence: `stt_failed` (the close
    is 1011) first; else what the STT reported (`lost`) over `no_final`, and `phrase_lost` over
    `phrase_truncated`. Acceptable because the client treats every reason the same way (explain,
    offer to repeat, never send by itself) and `text_sent` says what is on screen; the reason only
    picks the wording, and the more specific cause (an STT report) is the more useful one."""
    try:
        await websocket.send_json(
            {"type": "dictation_incomplete", "reason": reason, "text_sent": text_sent}
        )
    except Exception as e:  # noqa: BLE001 — frontera: el cliente puede haberse ido
        logger.debug(f"dictado: aviso no enviado ({describe_error(e)})")


async def _handshake(websocket: WebSocket) -> str | CloseFrame:
    """El token del handshake, o el cierre que toca."""
    try:
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=settings.HANDSHAKE_TIMEOUT_S)
    except TimeoutError:
        return Close.HANDSHAKE_TIMEOUT
    except KeyError:  # un primer frame binario (#232)
        return Close.HANDSHAKE_NOT_TEXT
    if len(raw) > settings.HANDSHAKE_MAX_BYTES:
        return Close.HANDSHAKE_TOO_LARGE
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return Close.HANDSHAKE_INVALID
    if not isinstance(data, dict):
        return Close.HANDSHAKE_INVALID
    protocol = data.get("protocol")
    if type(protocol) is not int or protocol != PROTOCOL_VERSION:
        return Close.PROTOCOL_UNSUPPORTED
    token = data.get("token")
    if not isinstance(token, str) or not token or len(token) > CREDENTIAL_MAX_LEN:
        return Close.HANDSHAKE_INVALID
    return token


_DICTATION = ACTIONS["speech.dictation"]


@router.websocket("/speech/dictation", dependencies=[Depends(declares(_DICTATION))])
async def dictation(websocket: WebSocket) -> None:
    await websocket.accept()
    try:
        token = await _handshake(websocket)
    except WebSocketDisconnect:
        return
    if isinstance(token, CloseFrame):
        logger.warning(f"Dictado rechazado en el handshake ({token.code}).")
        await send_close(websocket, token)
        return
    try:
        client, config = await db_client.get_session(token)
    except (ClientNotFound, ClientInactive):
        await send_close(websocket, Close.INVALID_CREDENTIAL)
        return
    except ValueError as e:  # configuración ilegible (C-r7-2)
        logger.error(f"Dictado: configuración del cliente ilegible: {describe_error(e)}")
        await send_close(websocket, Close.SETUP_FAILED)
        return
    actor = device_actor(client, "ws", websocket.state.request_id)
    decision = channel_decision(actor, _DICTATION, CONVERSATIONS_WRITE)
    if decision.effect != "allow":
        await audit(actor, decision)
        await send_close(websocket, Close.MISSING_SCOPE)
        return
    stt = websocket.scope["app"].state.speech.stt
    pairing = getattr(websocket.scope["app"].state, "vocabulary_pairing", None)
    if stt.name == "off":
        await _explain(websocket, "speech_off", False)
        await send_close(websocket, Close.SPEECH_UNAVAILABLE)
        return

    lock = asyncio.Lock()
    ended = False
    stopped: CloseFrame | None = None  # otro lo cerró (revocado o un dictado nuevo)
    pending = False  # una frase a medias: llegó una parcial y aún no su final
    heard = False  # audio sent since the last final: an open phrase for a session without partials
    # The STT reported lost or truncated text during the take (the reason to tell the client):
    # never close it 1000. A phrase a reconnect cut wins over a truncated final.
    lost: str | None = None
    sent = False  # a `transcription` went out in this take
    applied: tuple[str, ...] = ()  # rules that changed the final about to arrive (`on_applied`)
    # The final about to arrive was ended by the server, not by our `end` (`on_server_ended`).
    server_ended = False
    final = asyncio.Event()
    tasks: set[asyncio.Task] = set()

    async def send(payload: dict) -> bool:
        async with lock:
            try:
                await websocket.send_json(payload)
            except Exception as e:  # noqa: BLE001 — frontera: el cliente puede haberse ido
                logger.debug(f"[{client.id}] dictado: envío fallido ({describe_error(e)})")
                return False
            return True

    async def close_now(frame: CloseFrame, reason: str | None) -> None:
        async with lock:
            if reason is not None:
                await _explain(websocket, reason, sent)
            try:
                await send_close(websocket, frame)
            except Exception as e:  # noqa: BLE001 — frontera: el cliente puede haberse ido
                logger.debug(f"[{client.id}] dictado: cierre fallido ({describe_error(e)})")

    def stop(frame: CloseFrame, reason: str | None) -> None:
        nonlocal stopped
        if stopped is None:
            stopped = frame
            final.set()  # si ya esperaba la final, no espera más
            task = asyncio.create_task(close_now(frame, reason), name="dictation_stop")
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    async def on_applied(ids: tuple[str, ...]) -> None:
        nonlocal applied
        applied = ids  # they go with the final that follows; their use is noted in the background
        task = asyncio.create_task(note_applied(client, ids), name="dictation_vocabulary_usage")
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def on_server_ended() -> None:
        nonlocal server_ended
        server_ended = True  # it goes with the final that follows, like `on_applied`

    async def on_transcription(text: str, is_final: bool) -> None:
        nonlocal pending, heard, applied, sent, server_ended
        if not (text or is_final):
            return  # an empty partial says nothing
        # #599: a server-ended final is another phrase's, so it does not settle the take.
        # shortcut: a server-ended final that lost audio (`complete:false`) has its end reason
        # replaced by the loss reason, so it still looks like the answer to `end` and another
        # phrase's lossy final can settle the take early. The close is then 4901 phrase_truncated
        # (never a silent 1000), but the committed phrase's own final is dropped. The real fix
        # needs the transcriber to report who ended the utterance (fogarhome/fogar-transcriber#147).
        answers_end = is_final and not server_ended
        if is_final:
            server_ended = False
        pending = not is_final
        message: dict = {"type": "transcription" if is_final else "transcription_partial", "text": text}
        if is_final:
            heard = False
            # D-V13: only a final of a session that took the vocabulary waits, in memory, for the
            # message this person sends (G2); its id goes to the client, which may send it back.
            if text and session.vocabulary_supported:
                # The terms that really show up in it are in use: they do not expire.
                seen = asyncio.create_task(note_seen(client, text), name="dictation_vocabulary_terms")
                tasks.add(seen)
                seen.add_done_callback(tasks.discard)
                if pairing is not None and (dictation_id := pairing.note_final(client, text, applied)):
                    message["dictation_id"] = dictation_id  # additive and optional
            if applied:
                message["applied_replacements"] = list(applied)  # additive and optional
            applied = ()
        if text:  # empty final (fogar v2): it only closes the utterance, nothing to show
            if await send(message) and is_final:
                sent = True  # only once it went out: a cancelled or failed send shows nothing
        if answers_end and ended:
            final.set()

    async def on_settled() -> None:
        # Nothing sent can still bring a final (ElevenLabs): no need to wait SETTLE_S after `end`.
        # A half-said phrase (`pending`) still waits for its final.
        if ended and not pending:
            final.set()

    async def on_incomplete(reason: str | None) -> None:
        nonlocal pending, heard, lost
        pending = False
        heard = False
        if lost != "phrase_lost":
            lost = "phrase_lost" if reason == "phrase_interrupted" else "phrase_truncated"
        # A cut phrase has no final coming. A truncated one is followed by its own final, which
        # settles the take (`on_transcription`) once its text is sent: settling here would let the
        # main path cancel the STT task while that send is suspended.
        if ended and reason == "phrase_interrupted":
            final.set()

    async def ignore(*_args) -> None:
        return None

    lists = await stt_lists(stt.name, client)  # before taking the device's slot
    previous = _live.get(client.id)
    if previous is not None:
        previous(Close.SPEECH_UNAVAILABLE, "replaced")  # un dictado por aparato: gana el nuevo
    _live[client.id] = stop
    session = stt.open_session(
        client=client,
        params=SttParams(
            language=config.stt_language, vad_threshold=config.stt_vad_thold,
            vocabulary=lists.vocabulary, replacements=lists.replacements,
        ),
        callbacks=SttCallbacks(
            on_transcription=on_transcription, on_warning=ignore, on_status=ignore,
            on_incomplete=on_incomplete, on_applied=on_applied, on_server_ended=on_server_ended,
            on_settled=on_settled,
        ),
    )
    run: asyncio.Task | None = None
    watch = asyncio.create_task(_watch(client, stop, websocket.state.request_id), name="dictation_watch")
    close: CloseFrame = Close.NORMAL
    why: str | None = None  # why a 4901 close: told to the client just before it
    try:
        await session.start()
        run = asyncio.create_task(session.run(), name="dictation_stt")
        deadline = time.monotonic() + MAX_S
        while stopped is None and (left := deadline - time.monotonic()) > 0:
            try:
                message = await asyncio.wait_for(websocket.receive(), timeout=min(left, IDLE_S))
            except TimeoutError:
                break  # sin audio: la toma termina
            if message["type"] == "websocket.disconnect":
                return
            if message.get("bytes") is not None:
                await session.send_audio(message["bytes"])
                heard = True
            elif message.get("text") is not None:
                try:
                    kind = json.loads(message["text"]).get("type")
                except (ValueError, AttributeError):
                    kind = None
                if kind == "end":
                    break
        if stopped is not None:
            return  # ya cerrado: ni final ni más STT
        ended = True
        await session.send_end()
        # Con una frase a medias se espera su final; sin ella, solo un momento por si el último
        # audio (sin parcial aún) da una, salvo que la sesión diga antes que no queda nada por
        # contestar (`on_settled`). Una final de antes de `end` no se repite. Sin parciales
        # (fogar), el audio sin final es la frase a medias: fogar contesta cada `end` con una final.
        expect = pending or (not session.partials and heard)
        try:
            await asyncio.wait_for(final.wait(), timeout=FINAL_S if expect else SETTLE_S)
        except TimeoutError:
            if expect:
                close, why = Close.SPEECH_UNAVAILABLE, "no_final"  # el STT no cerró la frase
    except WebSocketDisconnect:
        return
    except Exception as e:  # noqa: BLE001 — frontera: un fallo del STT cierra la toma con 1011
        logger.error(f"[{client.id}] Dictado: fallo del STT ({describe_error(e)})")
        close, why = Close.INTERNAL_ERROR, "stt_failed"
    finally:
        if _live.get(client.id) is stop:
            del _live[client.id]
        watch.cancel()
        if run is not None:
            run.cancel()
        await asyncio.wait({watch} if run is None else {watch, run})
        await session.close()
        if tasks:
            await asyncio.wait(tasks)  # el cierre de `stop`, entero
    if stopped is not None:
        return  # revoked or replaced: `close_now` already closed it (and explained a 4901)
    if lost:
        if close is Close.NORMAL:
            close = Close.SPEECH_UNAVAILABLE  # the text may be incomplete: the client reviews it
        if close is Close.SPEECH_UNAVAILABLE:
            why = lost  # the more specific cause
    if why is not None:
        # No lock: the finally above ran the STT task, the session and every background task to
        # their end, and `stop` left `_live` first, so nothing else writes to the socket now.
        await _explain(websocket, why, sent)
    await send_close(websocket, close)
