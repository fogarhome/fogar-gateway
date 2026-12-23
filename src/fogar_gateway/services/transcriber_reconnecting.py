import asyncio
import logging
import time

from fogar_gateway.services.reconnection import (
    ConnectionState,
    ServiceHealth,
    ServiceStatus,
    describe_error,
    health_attr,
    reconnect_with_backoff,
    traceback_no_message,
)
from fogar_gateway.services.speech.ports import SttCallbacks, SttParams
from fogar_gateway.services.teardown import Teardown
from fogar_gateway.services.transcriber_client import TranscriberClient

logger = logging.getLogger(__name__)

# Warning code sent to the client when a reconnect cut the utterance in flight (E-r3-1).
PHRASE_INTERRUPTED = "phrase_interrupted"
# fogar-transcriber closes a connection that sent no frame for 30 s (SESSION_TIMEOUT_SEC; WebSocket
# pings do not count). A drop after this long without sending anything is that timeout. Tied to
# the server's setting: below 25 s there, idle closes take the RECONNECTING path (no loss).
IDLE_GAP_S = 25.0


class ReconnectingTranscriberClient:
    """Wraps TranscriberClient with exponential-backoff reconnection.

    One instance per audio session: it is the fogar `SttSession` (built by
    `FogarSttProvider.open_session()`). Protocol 2 keeps one connection for every utterance,
    so audio after a `commit` goes straight out: nothing is held between utterances.
    """

    state = health_attr("state")
    on_state_change = health_attr("on_state_change")
    _last_error = health_attr("last_error")

    def __init__(
        self,
        url: str,
        client_id: str,
        callbacks: SttCallbacks,
        params: SttParams,
        token: str = "",
        initial_backoff: float = 1.0,
        max_backoff: float = 60.0,
        max_duration: float = 300.0,
        partials: bool = True,
    ) -> None:
        self._client = TranscriberClient(url=url, client_id=client_id)
        self._client_id = client_id
        self._callbacks = callbacks
        self._initial_backoff = initial_backoff
        self._max_backoff = max_backoff
        self._max_duration = max_duration
        self._health = ServiceHealth("transcriber", ConnectionState.DEGRADED)
        self._closed = False
        self._run_task: asyncio.Task | None = None
        self._language = params.language
        self._endpointing_ms = params.endpointing_ms
        self._vocabulary = params.vocabulary  # personal data: sent in every `start`, never logged
        self._replacements = params.replacements
        self._token = token
        self.partials = partials  # SttSession: whether this session streams partials
        # E-r3-1: a drop mid-utterance loses its head; its tail must not pass as an order.
        # Audio sent since the last commit or server-ended final. Commits awaiting their final
        # are counted by the inner client (`_pending_finals`), which sees each final's reason.
        self._phrase_open = False
        self._lost = False  # this utterance lost audio: its final (and partials) are withheld
        self._last_sent = time.monotonic()  # last frame we sent, or the last connect

    @property
    def last_transcript_at(self) -> float | None:
        return self._client._last_transcription_at

    @property
    def vocabulary_supported(self) -> bool:
        """The connected server's `ready` carried `vocabulary_used` and `replacements_used`."""
        return self._client.vocabulary_supported

    @property
    def vocabulary_used(self) -> int:
        """How many of the terms sent the connected server took (its `ready.config`)."""
        return self._client.vocabulary_used

    def _set_state(self, state: ConnectionState) -> None:
        self._health.set_state(state)

    async def _connect(self) -> None:
        await self._client.connect(
            language=self._language,
            token=self._token,
            endpointing_ms=self._endpointing_ms,
            partials=self.partials,
            vocabulary=self._vocabulary,
            replacements=self._replacements,
        )
        self._last_sent = time.monotonic()

    async def start(self) -> None:
        """Attempts the initial connection. Never raises: on failure this
        just leaves state=RECONNECTING for run() to pick up in the background."""
        if self._closed:
            return
        try:
            await self._connect()
            self._health.mark_connected()
        except Exception as e:  # noqa: BLE001 — boundary: start() never raises (contract)
            self._last_error = describe_error(e)
            logger.error(
                "[%s] transcriber initial connect failed: %s", self._client_id, describe_error(e)
            )
            self._set_state(ConnectionState.RECONNECTING)
        if self._closed:
            # close() came while connect() was in flight: the socket that just opened has
            # no owner, it is closed here (close() is idempotent).
            await self._client.close()

    async def send_audio(self, audio_bytes: bytes) -> None:
        if self.state != ConnectionState.DEGRADED:  # E-r4-3: `unavailable` already told them
            self._phrase_open = True
        self._last_sent = time.monotonic()
        await self._client.send_audio(audio_bytes)
        if self._phrase_open and not self._client._is_ready:  # the inner client dropped it
            self._lost = True

    async def send_end(self) -> None:
        self._last_sent = time.monotonic()
        if await self._client.send_end():
            self._phrase_open = False
        elif self._phrase_open:
            await self._phrase_lost()  # this end was dropped: no final will ever come

    async def _phrase_lost(self) -> None:
        """The utterance in flight when the connection dropped is gone: tell the client to
        repeat it (a fixed code, never the text) instead of passing on a truncated final."""
        self._phrase_open = self._lost = False
        await self._warn_lost()

    async def _warn_lost(self) -> None:
        if self.state == ConnectionState.DEGRADED:  # E-r4-3: the client already has `unavailable`
            return
        logger.warning("[%s] transcriber: utterance cut by a reconnect, final withheld",
                       self._client_id)
        await self._callbacks.on_incomplete(PHRASE_INTERRUPTED)
        await self._callbacks.on_warning(PHRASE_INTERRUPTED, None)

    async def _on_transcription(self, text: str, is_final: bool) -> None:
        if is_final and self._client.last_final_server_ended:
            # The server closed the utterance in flight. shortcut: audio already sent for the
            # next one is not tracked until more arrives (one frame with continuous streaming).
            self._phrase_open = False
        if self._lost:
            if is_final:
                await self._phrase_lost()
            return  # partials of a cut utterance are dropped with it
        if is_final and self._client.last_final_server_ended and self._callbacks.on_server_ended:
            await self._callbacks.on_server_ended()
        applied = self._client.last_final_applied if is_final else ()
        if applied and self._callbacks.on_applied is not None:
            await self._callbacks.on_applied(applied)
        await self._callbacks.on_transcription(text, is_final)

    async def _on_incomplete(self, reason: str | None) -> None:
        if not self._lost:  # a withheld final reports phrase_interrupted instead: one per utterance
            await self._callbacks.on_incomplete(reason)

    async def close(self) -> None:
        self._closed = True
        # G-52 (#221): Teardown finishes the close even if the caller is cancelled and re-raises
        # that cancellation at the end. The listen loop lets go at once when cancelled (2 s bound
        # a hung one); closing the socket gets 12 s, over websockets' close_timeout (10 s).
        async with Teardown(f"[{self._client_id}] transcriber close") as td:
            await td.cancel(self._run_task, "listen loop", timeout=2.0)
            await td.step(self._client.close(), "socket close", timeout=12.0)

    async def run(self) -> None:
        """Supervises the listen loop for the session's lifetime: listens,
        and on an unexpected drop, reconnects with backoff and resumes
        listening — until close() is called or reconnection is exhausted
        (DEGRADED, in which case this returns and the session continues
        without a working transcriber for the rest of its lifetime)."""
        self._run_task = asyncio.current_task()
        while not self._closed:
            if self.state != ConnectionState.CONNECTED:
                if not await self._reconnect_loop():
                    return  # DEGRADED for good

            self._client._dropped_unexpectedly = False
            try:
                cb = self._callbacks
                await self._client.listen_loop(
                    self._on_transcription, cb.on_warning, cb.on_status, self._on_incomplete
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — boundary: the failure degrades, never closes the session
                # Unexpected failure (e.g. a bug in the transcription callback), not a
                # connection drop: don't reconnect, don't close the session — degrade
                # so the client gets `status unavailable` via on_state_change (#131).
                self._last_error = describe_error(e)
                logger.error(
                    "[%s] transcriber listen loop crashed (%s) — DEGRADED.",
                    self._client_id,
                    self._last_error,
                )
                logger.debug("[%s] listen loop: %s", self._client_id, traceback_no_message(e))
                self._set_state(ConnectionState.DEGRADED)
                return

            if self._closed or not self._client._dropped_unexpectedly:
                return  # our own close(): not a failure, don't reconnect
            # Committed utterances whose final will never come (connect() resets the count).
            # shortcut: a commit that crossed an endpointing final only had an empty final
            # left to come, so this can ask to repeat text already delivered (safe side).
            warned = self._client._pending_finals > 0
            if warned:
                await self._warn_lost()
            if time.monotonic() - self._last_sent >= IDLE_GAP_S:
                # The server's idle timeout (30 s with no frame; pings do not count): the client
                # went quiet, silence frames after the last final included. Only an utterance
                # with text is lost; reopen without telling the client. A failed reopen takes the
                # normal path with its backoff. Not a flap: nothing was sent since the connect
                # either. Cost: a session that never streams reopens every 30 s (info logs).
                if self._client._last_partial is not None and not warned:
                    await self._warn_lost()
                self._phrase_open = self._lost = False
                if await self._quiet_reopen():
                    continue
            elif self._phrase_open:  # the rest goes to the new connection, without its head
                self._lost = True
            self._set_state(ConnectionState.RECONNECTING)

    async def _quiet_reopen(self) -> bool:
        try:
            await self._connect()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — boundary: the failure goes to reconnect with backoff
            logger.info("[%s] transcriber: quiet reopen failed (%s)", self._client_id, describe_error(e))
            return False
        self._health.mark_connected()  # measures this connection's life (E-r2-1)
        return True

    async def _reconnect_loop(self) -> bool:
        return await reconnect_with_backoff(
            self._connect,
            self._health,
            initial_backoff=self._initial_backoff,
            max_backoff=self._max_backoff,
            max_duration=self._max_duration,
            label=f"{self._client_id} transcriber",
        )

    def status(self) -> ServiceStatus:
        return self._health.status()
