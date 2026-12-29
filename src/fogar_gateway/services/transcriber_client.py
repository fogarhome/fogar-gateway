"""WebSocket client for fogar-transcriber, protocol 2 (`clients/API_GUIDE.md` in that repo).

One connection carries many utterances: `start` -> `ready`, binary audio, `commit` per
utterance. The server answers each utterance with confirmed `segment`s, provisional
`partial`s (open chunk only) and exactly one `final`. This client turns those into the
gateway's `on_transcription(text, is_final)`, with partials carrying the whole utterance so far.
"""

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import cast

import websockets
from pydantic import ValidationError
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed
from websockets.protocol import State

from fogar_gateway.core.config import settings
from fogar_gateway.models.schemas import TranscriberMessage
from fogar_gateway.services.reconnection import (
    describe_error,
    ping_ready,
    safe_code,
    send_or_abort,
)
from fogar_gateway.services.speech.ports import Replacement

logger = logging.getLogger(__name__)

PROTOCOL = 2
# A transcriber that stops reading for this long is hung: the socket is aborted and reconnected
# (E-r6-1). A healthy one takes a 20 ms frame at once; this only bounds the session's input loop.
SEND_TIMEOUT_S = 5.0
# Same limit as the server's own (1 MB per message): a 30 min utterance's final fits easily.
MAX_FRAME_BYTES = 1 << 20
# A final with one of these reasons was ended by the server, not answering one of our commits.
_SERVER_ENDED = frozenset({"endpointing", "silence_timeout"})


class TranscriberHandshakeError(RuntimeError):
    """The handshake failed. `stable_code` carries only the frame's (sanitised) code, never
    its `message` (#238); describe_error uses it in logs and last_error."""

    def __init__(self, code: object) -> None:
        self.code = safe_code(code)  # e.g. AUTH_FAILED: `fogar-gw onboard` tells auth apart
        self.stable_code = f"transcriber_handshake_failed[{self.code}]"
        super().__init__(self.stable_code)


def _join(*parts: str) -> str:
    """Same rule as fogar-agent's `join`: trimmed pieces, one space, no empties."""
    return " ".join(p.strip() for p in parts if p and p.strip())


class TranscriberClient:
    """One WebSocket connection to fogar-transcriber (protocol 2)."""

    def __init__(self, url: str, client_id: str):
        self.url = url
        self.client_id = client_id
        self.ws: ClientConnection | None = None
        self._is_ready = False
        self._session_id: str | None = None  # from `ready`
        self._dropped_unexpectedly: bool = False
        self._closing = False  # only close(): send_audio also lowers _is_ready on a closed socket
        self._last_transcription_at: float | None = None
        self._confirmed = ""  # segments of the open utterance
        self._last_partial: str | None = None
        # Commits whose final has not come yet. Here, not in the wrapper: only this loop sees a
        # final's `reason`, and a server-ended final must not settle one of our commits.
        self._pending_finals = 0
        self.last_final_server_ended = False  # the last final was endpointing/silence_timeout
        # Vocabulary and rules (personal data: only counts are ever logged). `vocabulary_supported`:
        # the last `ready` carried `vocabulary_used` and `replacements_used`, so this server knows
        # them (an older one ignores unknown `start` fields and never says). `last_final_applied`:
        # the ids the last final reports, kept to those this connection sent.
        self.vocabulary_supported = False
        self.vocabulary_used = 0  # `ready.config.vocabulary_used`: how many terms it took (0 = none)
        self._sent_rule_ids: frozenset[str] = frozenset()
        self.last_final_applied: tuple[str, ...] = ()

    async def connect(
        self,
        language: str = "es",
        token: str = "",
        endpointing_ms: int | None = None,
        partials: bool = True,
        vocabulary: Sequence[str] = (),
        replacements: Sequence[Replacement] = (),
    ) -> None:
        """Opens the socket and sends `start`. The frame carries the token, the vocabulary and
        the rules: none of them is ever logged (the vocabulary and rules only as counts).

        A transcriber that rejects the `start` with `INVALID_CONFIG` while it carried vocabulary
        or rules (a limit of its own that ours does not match) is tried ONCE more, in the same
        attempt, without them: voice works, only the personalisation is missing (and
        `vocabulary_supported` stays False for that connection). Only the code and the counts
        are logged."""
        try:
            await self._connect(
                language, token, endpointing_ms, partials, vocabulary, replacements
            )
        except TranscriberHandshakeError as e:
            if e.code != "INVALID_CONFIG" or not (vocabulary or replacements):
                raise
            logger.warning(
                f"[{self.client_id}] Transcriber rejected the start (INVALID_CONFIG) with "
                f"vocabulary={len(vocabulary)} replacements={len(replacements)}: "
                "retrying without them"
            )
            await self._connect(language, token, endpointing_ms, partials, (), ())
            self.vocabulary_supported = False
            self.vocabulary_used = 0

    async def _connect(
        self,
        language: str,
        token: str,
        endpointing_ms: int | None,
        partials: bool,
        vocabulary: Sequence[str],
        replacements: Sequence[Replacement],
    ) -> None:
        ok = False
        self._confirmed, self._last_partial, self._pending_finals = "", None, 0
        self.vocabulary_supported = False
        self.vocabulary_used = 0
        self.last_final_applied = ()
        self._sent_rule_ids = frozenset(r.id for r in replacements)
        try:
            # E-r8-1: close_timeout=1 (not the default 10 s) when closing after a failed connect.
            self.ws = await websockets.connect(
                f"ws://{self.url}/", close_timeout=1, max_size=MAX_FRAME_BYTES, proxy=None
            )

            start: dict[str, object] = {
                "type": "start", "protocol": PROTOCOL, "language": language, "partials": partials,
            }
            if token:
                start["token"] = token
            if endpointing_ms:
                start["endpointing"] = {"silence_ms": endpointing_ms}
            if vocabulary:
                start["vocabulary"] = list(vocabulary)
            if replacements:
                start["replacements"] = [
                    {"id": r.id, "from": r.from_text, "to": r.to_text} for r in replacements
                ]
            logger.info(
                f"[{self.client_id}] Connecting to the transcriber (ws://{self.url}/) "
                f"lang={language!r} endpointing_ms={endpointing_ms} partials={partials} "
                f"vocabulary={len(vocabulary)} replacements={len(replacements)}"
            )
            await self.ws.send(json.dumps(start))

            # Bounded (#134): a transcriber that accepts the upgrade but never sends
            # `ready` would otherwise wedge connect() — and _reconnect_loop with it.
            response = await asyncio.wait_for(
                self.ws.recv(), timeout=settings.TRANSCRIBER_READY_TIMEOUT_S
            )
            msg = TranscriberMessage(**json.loads(response))

            if msg.type == "ready" and msg.protocol == PROTOCOL:
                self._is_ready = True
                self._session_id = msg.session_id
                cfg = msg.config if isinstance(msg.config, dict) else {}
                used = (cfg.get("vocabulary_used"), cfg.get("replacements_used"))
                self.vocabulary_supported = all(type(n) is int and n >= 0 for n in used)
                self.vocabulary_used = cast(int, used[0]) if self.vocabulary_supported else 0
                logger.info(
                    f"[{self.client_id}] Transcriber ready. session_id={self._session_id!r} "
                    f"vocabulary_used={used[0] if self.vocabulary_supported else None} "
                    f"replacements_used={used[1] if self.vocabulary_supported else None}"
                )
                ok = True
            elif msg.type == "error":
                # Only the code: the transcriber's `message` never reaches logs or last_error (#238).
                raise TranscriberHandshakeError(msg.code)
            else:  # a protocol 1 server answers `ready` without `protocol: 2`
                raise TranscriberHandshakeError("unexpected_frame")

        except Exception as e:
            logger.error(f"[{self.client_id}] Transcriber connect failed: {describe_error(e)}")
            raise
        finally:
            # Also when connect() is cancelled (#221): the open socket is not left ownerless.
            if not ok and self.ws is not None:
                try:
                    await self.ws.close()
                except Exception as e:  # noqa: BLE001 — cleanup after a failed connect
                    logger.debug(
                        f"[{self.client_id}] Closing the socket after a failed connect: {describe_error(e)}"
                    )
                self.ws = None

    async def send_audio(self, audio_bytes: bytes):
        """Sends a raw float32 PCM frame."""
        if not self._is_ready or not self.ws:
            return
        try:
            await send_or_abort(self.ws, audio_bytes, SEND_TIMEOUT_S, f"[{self.client_id}] transcriber")
        except ConnectionClosed:
            self._is_ready = False
            logger.warning(f"[{self.client_id}] Audio sent to a closed transcriber socket.")

    async def send_end(self) -> bool:
        """`commit`: ends the utterance. Always answered with a `final`, empty if there was no
        new audio (D-G3). True if it went out."""
        if not self._is_ready or not self.ws:
            return False
        # Before the send: the final may be read while the send is still draining.
        ws = self.ws
        self._pending_finals += 1
        try:
            await send_or_abort(
                ws, json.dumps({"type": "commit"}), SEND_TIMEOUT_S, f"[{self.client_id}] transcriber"
            )
            return True
        except ConnectionClosed:
            if self.ws is ws:  # a reconnect in between already reset the count
                self._pending_finals = max(0, self._pending_finals - 1)
                self._is_ready = False
            return False

    async def listen_loop(
        self,
        on_transcription_callback: Callable[[str, bool], Awaitable[None]],
        on_warning_callback: Callable[[str, str | None], Awaitable[None]] | None = None,
        on_status_callback: Callable[[str, str | None], Awaitable[None]] | None = None,
        on_incomplete_callback: Callable[[str | None], Awaitable[None]] | None = None,
    ):
        """Reads server frames until the socket closes.

        segment -> confirmed text grows, partial (whole utterance so far); partial -> confirmed
        + the open chunk's guess; final -> (text, True), also when empty. `complete:false`
        reports on_incomplete(reason) first. Frame contents are never logged (#216).
        """
        if not self.ws:
            return

        try:
            async for message in self.ws:
                if isinstance(message, bytes):  # the server only sends text frames
                    logger.warning(f"[{self.client_id}] Transcriber sent a binary frame, dropped")
                    continue
                try:
                    data = json.loads(message)
                except (ValueError, RecursionError):
                    # Not JSON, or nested too deep (`[[[[…`): one bad frame must not end STT.
                    logger.warning(f"[{self.client_id}] Transcriber sent a non-JSON frame")
                    continue
                try:
                    t_msg = TranscriberMessage(**data)
                except (ValidationError, TypeError) as e:
                    # Valid JSON with an unexpected shape (#131): skip it, keep listening.
                    logger.warning(
                        f"[{self.client_id}] Transcriber frame with an invalid schema dropped "
                        f"({type(e).__name__})"
                    )
                    continue

                if t_msg.type in ("segment", "partial"):
                    if t_msg.type == "segment":
                        self._confirmed = _join(self._confirmed, t_msg.text or "")
                        text = self._confirmed
                    else:
                        text = _join(self._confirmed, t_msg.text or "")
                    if text and text != self._last_partial:
                        self._last_partial = text
                        self._last_transcription_at = time.monotonic()
                        await on_transcription_callback(text, False)

                elif t_msg.type == "final":
                    # `text` (cleaned by the transcriber rules), never `raw_text`: it is what the person
                    # sees and what the vocabulary learning pairs with the message they send.
                    text = (t_msg.text or "").strip()
                    self._confirmed, self._last_partial = "", None
                    self.last_final_server_ended = t_msg.reason in _SERVER_ENDED
                    # A loss reason (buffer_full...) replaces the end reason in the server's final, so
                    # it cannot tell our commit's answer from a server-ended utterance: it settles no
                    # commit (#542). shortcut: if it did answer ours, the count stays one high until
                    # the next connect and a later drop asks to repeat (safe side); the exact fix
                    # needs the server to say who ended the utterance.
                    if not self.last_final_server_ended and t_msg.complete is not False:
                        self._pending_finals = max(0, self._pending_finals - 1)
                    # Only ids this connection sent (the server's frame is untrusted), once each.
                    applied = t_msg.applied_replacements
                    self.last_final_applied = tuple(dict.fromkeys(
                        i for i in (applied if isinstance(applied, list) else ())
                        if isinstance(i, str) and i in self._sent_rule_ids
                    ))
                    if text:
                        self._last_transcription_at = time.monotonic()
                    if t_msg.complete is False:
                        reason = safe_code(t_msg.reason) if t_msg.reason is not None else None
                        logger.warning(f"[{self.client_id}] Incomplete final (reason={reason!r})")
                        if on_incomplete_callback:
                            await on_incomplete_callback(reason)
                    await on_transcription_callback(text, True)

                elif t_msg.type == "status":
                    if on_status_callback and t_msg.state:
                        reason = safe_code(t_msg.reason) if t_msg.reason is not None else None
                        await on_status_callback(safe_code(t_msg.state), reason)

                elif t_msg.type == "warning":
                    code = safe_code(t_msg.code)
                    logger.warning(f"[{self.client_id}] Transcriber warning [{code}]")
                    if on_warning_callback:
                        await on_warning_callback(code, t_msg.message)

                elif t_msg.type == "error":
                    logger.error(f"[{self.client_id}] Transcriber error [{safe_code(t_msg.code)}]")
        except ConnectionClosed:
            pass  # 1000/1001 (ConnectionClosedOK) don't even get here: `async for` just ends
        # Any close we did not ask for is a drop, whatever the code (an idle close is 1006/1000).
        if not self._closing:
            self._dropped_unexpectedly = True
        self._is_ready = False
        logger.info(
            f"[{self.client_id}] Transcriber listen loop ended (code={getattr(self.ws, 'close_code', None)})."
        )

    ping = staticmethod(ping_ready)  # GET /ready (503 "busy" with the GPU saturated)

    async def close(self):
        self._closing = True
        self._is_ready = False
        ws = self.ws  # E-r8-2: a cancelled connect sets it to None while we wait
        if ws:
            # `websockets.asyncio` has no `.closed` (G-01, #214): close() is idempotent,
            # so no state check is needed. A failure is logged (type only), never swallowed.
            try:
                await ws.close()
            except Exception as e:  # noqa: BLE001 — cleanup: the failure is logged
                logger.warning(
                    f"[{self.client_id}] Transcriber close failed ({type(e).__name__})"
                )
            finally:
                # A-r7-1: cancelled while waiting on a peer that does not read: abort the socket.
                if ws.state is not State.CLOSED:
                    ws.transport.abort()
