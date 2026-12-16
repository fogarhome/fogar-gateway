"""STT with a fallback (`STT_PROVIDER=fogar` + `STT_FALLBACK=elevenlabs`, D-G4/D-G5/D-G6).

The provider is picked per session, when it opens, never mid-session: fogar if its last
`/ready` probe (cached 10 s, refreshed with a 0.5 s budget) said yes and the session's
`start()` connected; otherwise an ElevenLabs session. A fogar drop mid-session stays with
fogar and its backoff; the next session will go to the fallback while fogar is not ready.
`/ready` and `status()` keep reporting fogar, so the operator sees it is down (D-G6).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.reconnection import ConnectionState, ServiceStatus
from fogar_gateway.services.speech.ports import (
    SpeechToTextProvider,
    SttCallbacks,
    SttCapabilities,
    SttParams,
    SttSession,
)

logger = logging.getLogger(__name__)

PROBE_TTL_S = 10.0  # a probe result younger than this is reused
PROBE_BUDGET_S = 0.5  # refreshing it at session open: loopback answers in milliseconds


class FallbackSttProvider:
    def __init__(self, primary: SpeechToTextProvider, fallback: SpeechToTextProvider) -> None:
        self.primary = primary
        self.fallback = fallback
        self.name = primary.name
        # The watchdog's grace for the first result: the slower of the two (ElevenLabs).
        self.capabilities = SttCapabilities(
            warmup_s=max(primary.capabilities.warmup_s, fallback.capabilities.warmup_s)
        )
        self.fallback_sessions = 0
        self._probe: tuple[float, bool] | None = None  # (monotonic time, ready)

    # state and its hook are fogar's: /ready and the broadcasts talk about fogar (D-G6).
    @property
    def state(self) -> ConnectionState:
        return self.primary.state

    @state.setter
    def state(self, value: ConnectionState) -> None:
        self.primary.state = value

    @property
    def on_state_change(self) -> Callable[[ConnectionState], None] | None:
        return self.primary.on_state_change

    @on_state_change.setter
    def on_state_change(self, hook: Callable[[ConnectionState], None] | None) -> None:
        self.primary.on_state_change = hook

    def open_session(
        self, *, client: Client, params: SttParams, callbacks: SttCallbacks
    ) -> SttSession:
        return _FallbackSession(self, client, params, callbacks)

    async def probe(self) -> bool:
        ready = await self.primary.probe()
        self._probe = (time.monotonic(), ready)
        return ready

    async def primary_ready(self) -> bool:
        if self._probe is not None and time.monotonic() - self._probe[0] < PROBE_TTL_S:
            return self._probe[1]
        try:
            return await asyncio.wait_for(self.probe(), PROBE_BUDGET_S)
        except TimeoutError:
            # A slow probe is no answer: not cached, and fogar's start() decides. Caching it
            # as False would send every session of the next 10 s to the paid provider.
            return True

    def status(self) -> ServiceStatus:
        return self.primary.status()

    def counters(self) -> dict:
        extra = getattr(self.fallback, "counters", None)
        return {"stt_fallback_sessions": self.fallback_sessions, **(extra() if callable(extra) else {})}

    async def start(self) -> None:
        await self.primary.start()
        await self.fallback.start()

    async def aclose(self) -> None:
        try:
            await self.primary.aclose()
        finally:
            await self.fallback.aclose()


class _FallbackSession:
    """Opens the fogar session or the fallback one in start(), then delegates to it."""

    def __init__(
        self, p: FallbackSttProvider, client: Client, params: SttParams, callbacks: SttCallbacks
    ) -> None:
        self._p = p
        self._open = lambda provider: provider.open_session(client=client, params=params, callbacks=callbacks)
        self._client_id = client.id
        self._inner: SttSession | None = None
        self._hook: Callable[[ConnectionState], None] | None = None
        self._closed = False

    @property
    def state(self) -> ConnectionState:
        return self._inner.state if self._inner is not None else ConnectionState.DEGRADED

    @state.setter
    def state(self, value: ConnectionState) -> None:
        if self._inner is not None:
            self._inner.state = value

    @property
    def on_state_change(self) -> Callable[[ConnectionState], None] | None:
        return self._hook

    @on_state_change.setter
    def on_state_change(self, hook: Callable[[ConnectionState], None] | None) -> None:
        self._hook = hook
        if self._inner is not None:
            self._inner.on_state_change = hook

    @property
    def last_transcript_at(self) -> float | None:
        return self._inner.last_transcript_at if self._inner is not None else None

    @property
    def partials(self) -> bool:
        return self._inner.partials if self._inner is not None else True  # until one is picked

    @property
    def vocabulary_supported(self) -> bool:
        return self._inner.vocabulary_supported if self._inner is not None else False

    @property
    def vocabulary_used(self) -> int:
        return self._inner.vocabulary_used if self._inner is not None else 0

    async def start(self) -> None:
        """Never raises (port contract): both inner start()s never raise either."""
        why = "unready"
        # A fallback that is dead for good (bad key, quota) would drop the audio for the whole
        # session: stay with fogar, whose backoff recovers when it comes back (today's path).
        fallback_dead = self._p.fallback.state == ConnectionState.DEGRADED
        if fallback_dead or await self._p.primary_ready():
            inner = self._open(self._p.primary)
            inner.on_state_change = self._hook
            await inner.start()
            if inner.state == ConnectionState.CONNECTED or fallback_dead or self._closed:
                self._inner = inner
                return await self._close_if_closed()
            # Only the stable code (e.g. transcriber_handshake_failed[QUEUE_FULL]), never text.
            status = getattr(inner, "status", None)
            why = (status().last_error if callable(status) else None) or "start_failed"
            await inner.close()
        if self._closed:  # close() came during the probe: open nothing
            return
        self._p.fallback_sessions += 1
        logger.info("[%s] STT fallback[%s]: this session uses %s", self._client_id, why, self._p.fallback.name)
        self._inner = self._open(self._p.fallback)
        self._inner.on_state_change = self._hook
        await self._inner.start()
        await self._close_if_closed()

    async def _close_if_closed(self) -> None:
        if self._closed and self._inner is not None:  # close() came while start() was in flight
            await self._inner.close()

    async def send_audio(self, frame: bytes) -> None:
        if self._inner is not None:
            await self._inner.send_audio(frame)

    async def send_end(self) -> None:
        if self._inner is not None:
            await self._inner.send_end()

    async def run(self) -> None:
        if self._inner is not None:
            await self._inner.run()

    async def close(self) -> None:
        self._closed = True
        if self._inner is not None:
            await self._inner.close()
