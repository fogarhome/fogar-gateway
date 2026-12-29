import asyncio
import logging
import time
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum

import httpx
from websockets.exceptions import ConnectionClosedError

logger = logging.getLogger(__name__)

# Tests swap this name; patching asyncio.sleep would change it process-wide.
_sleep = asyncio.sleep

# E-r2-1: a connection that lived less than this is a flap; from the second flap in a row
# the reconnect waits (the first one reconnects at once, E-r3-1).
STABLE_CONNECTION_S = 10.0


async def send_or_abort(ws, data: str | bytes, timeout: float, label: str) -> None:
    """`ws.send` with a deadline (E-r6-1). A peer that stops reading (hung process, host gone
    with TCP open) blocks `send` in drain with no limit of its own, and with it whoever awaits
    it (the session's input loop). On timeout the transport is aborted, so the reader sees the
    drop and reconnects, and this raises ConnectionClosed like any other closed socket."""
    try:
        async with asyncio.timeout(timeout):
            await ws.send(data)
    except TimeoutError:
        logger.warning("%s: el envío no avanzó en %.1f s; se aborta la conexión", label, timeout)
        ws.transport.abort()  # not close(): it would wait close_timeout on a peer that doesn't read
        raise ConnectionClosedError(None, None) from None


class ConnectionState(Enum):
    CONNECTED = "CONNECTED"
    RECONNECTING = "RECONNECTING"
    DEGRADED = "DEGRADED"


@dataclass
class ServiceStatus:
    name: str
    state: ConnectionState
    connected_at: datetime | None
    reconnect_attempts: int
    last_error: str | None


def to_wire_state(state: ConnectionState) -> str:
    """Maps a ConnectionState to the client-facing `status` wire vocabulary.

    Only call this at an actual transition — the caller decides whether a
    transition is worth notifying a client about at all (e.g. don't call
    this for CONNECTED on a session's very first successful connect, since
    nothing was ever broken).
    """
    return {
        ConnectionState.CONNECTED: "restored",
        ConnectionState.RECONNECTING: "reconnecting",
        ConnectionState.DEGRADED: "unavailable",
    }[state]


def traceback_no_message(exc: BaseException) -> str:
    """Traceback as `file:line in func` entries plus the exception type: never the
    exception message nor source lines, which could carry frame/user content."""
    entries = traceback.extract_tb(exc.__traceback__)
    where = " <- ".join(f"{e.filename.split('/')[-1]}:{e.lineno} in {e.name}" for e in entries)
    return f"{type(exc).__name__} at {where}"


def describe_error(exc: BaseException) -> str:
    """Stable, content-free description of a failure for `last_error` and logs: the
    exception's own `stable_code` when it declares one (e.g. the handshake error),
    otherwise just its type name. Never `str(exc)` (#228)."""
    code = getattr(exc, "stable_code", None)
    return code if isinstance(code, str) else type(exc).__name__


def safe_code(code: object) -> str:
    """A provider-sent `code`/`reason`/`state` fit for logs and client frames: a short
    identifier, or "unknown". Frames from the transcriber/TTS are untrusted text (#260)."""
    if isinstance(code, str) and code.isidentifier() and len(code) <= 40:
        return code
    return "unknown"


async def ping_ready(url: str) -> bool:
    """True if `http://<url>/ready` answers 2xx (fogar-transcriber and fogar-speaker, #101).

    /ready, not /health: /health is pure liveness, /ready reflects real readiness
    (503 while busy or the engine isn't loaded). `url` is host:port; empty -> False.
    """
    if not url:
        return False
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            r = await client.get(f"http://{url}/ready", timeout=5.0)
            return r.is_success
    except Exception as e:  # noqa: BLE001 — sonda de salud: cualquier fallo es «no listo»
        logger.debug("ping_ready %s failed: %s", url, describe_error(e))
        return False


def health_attr(name: str) -> property:
    """Read/write property forwarding `name` to the wrapper's `self._health`, so a
    wrapper keeps its historical attributes (`state`, `on_state_change`, ...)
    while the data lives in the composed ServiceHealth."""

    def getter(self):
        return getattr(self._health, name)

    def setter(self, value) -> None:
        setattr(self._health, name, value)

    return property(getter, setter)


class ServiceHealth:
    """Observable connection state of one service, shared by composition.

    Each reconnecting wrapper *has* one of these (no inheritance, issue #126):
    it owns `state`, the counters `status()` reports, and the `on_state_change`
    hook. `set_state()` fires the hook only on an actual transition, so callers
    can record every attempt without re-broadcasting "still down"/"still up".
    """

    def __init__(self, name: str, initial_state: ConnectionState) -> None:
        self.name = name
        self.state = initial_state
        self.connected_at: datetime | None = None
        self.reconnect_attempts = 0
        self.last_error: str | None = None
        self.on_state_change: Callable[[ConnectionState], None] | None = None
        # E-r2-1: monotonic time of the last connect, the next wait before reconnecting after
        # a connection that died young (0: none pending) and when the last such wait ended.
        self.connected_mono: float | None = None
        self.flap_backoff = 0.0
        self.flap_at: float | None = None

    def set_state(self, state: ConnectionState) -> None:
        if state == self.state:
            return
        self.state = state
        if self.on_state_change:
            # G-53 (#221): the hook is the caller's code; its failure is logged here and
            # never counts as a failed reconnect attempt nor escapes the reconnect task.
            try:
                self.on_state_change(state)
            except Exception as e:  # noqa: BLE001 — frontera: hook externo de estado
                logger.warning(
                    "[%s] on_state_change hook failed (%s)", self.name, describe_error(e)
                )
                logger.debug("[%s] on_state_change: %s", self.name, traceback_no_message(e))

    def mark_connected(self) -> None:
        # Fields first, hook last: a callback calling status() sees the final state.
        self.connected_at = datetime.now(UTC)
        self.connected_mono = time.monotonic()
        # A connect long after the last flap (a reopen outside reconnect_with_backoff) starts
        # clean; the connect that follows a flap wait keeps the doubled backoff.
        if self.flap_at is not None and self.connected_mono - self.flap_at >= STABLE_CONNECTION_S:
            self.flap_backoff = 0.0
        self.reconnect_attempts = 0
        self.last_error = None
        self.set_state(ConnectionState.CONNECTED)

    def mark_attempt_failed(self, error: str) -> None:
        self.reconnect_attempts += 1
        self.last_error = error

    def status(self) -> ServiceStatus:
        return ServiceStatus(
            name=self.name,
            state=self.state,
            connected_at=self.connected_at,
            reconnect_attempts=self.reconnect_attempts,
            last_error=self.last_error,
        )


async def _wait_or_wake(delay: float, *events: asyncio.Event | None) -> bool:
    """Waits `delay` s (through the patchable `_sleep`) or until one of `events` (None ones
    skipped) is set. True if woken."""
    sleeper = asyncio.ensure_future(_sleep(delay))
    wakers = [asyncio.ensure_future(e.wait()) for e in events if e is not None]
    try:
        done, _ = await asyncio.wait({sleeper, *wakers}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for f in (sleeper, *wakers):
            f.cancel()
    return any(w in done for w in wakers)


async def reconnect_with_backoff(
    attempt: Callable[[], Awaitable[None]],
    health: ServiceHealth,
    *,
    initial_backoff: float,
    max_backoff: float,
    max_duration: float | None,
    label: str,
    wake: asyncio.Event | None = None,
    demand: asyncio.Event | None = None,
) -> bool:
    """Retries `attempt()` with exponential backoff until it succeeds or `max_duration`
    elapses (`None`: never gives up, #272). True on success (health -> CONNECTED); False once
    exhausted (health -> DEGRADED). With `wake`, setting the event cuts the current wait short
    and resets the backoff to `initial_backoff` (the event is cleared before each attempt).
    If the last connection lived less than `STABLE_CONNECTION_S` (a server that accepts and
    closes soon), it first waits `health.flap_backoff`: nothing on the first such flap, then
    `initial_backoff` doubled on each further one up to `max_backoff`, reset by a connection
    that lasts (`wake` cuts it short, back to `initial_backoff`) (E-r2-1, E-r3-1); that wait counts towards `max_duration`.
    `demand` (a device waiting for the service, rate-limited by the caller) ends the backoff
    wait too, but neither doubles nor resets the backoff: after that extra attempt the wait
    starts over with the same backoff. It never cuts the flap wait, so devices that insist
    cannot turn a server that accepts and closes into a reconnect storm, and one set during an
    attempt is dropped when that attempt fails. There is never more than one attempt at once,
    but attempts slower than the caller's rate limit can follow each other. Cancellation propagates."""
    start = time.monotonic()
    if health.connected_mono is not None:
        if start - health.connected_mono < STABLE_CONNECTION_S:
            # The first early drop reconnects at once (a lone cut must not lose the phrase in
            # flight, E-r3-1); only a second one in a row starts waiting.
            delay = health.flap_backoff
            health.flap_backoff = min(max(delay * 2, initial_backoff), max_backoff)
            logger.warning("[%s] connection dropped soon after connecting%s.", label,
                           f" — waiting {delay:.1f}s" if delay else "")
            if delay:
                if wake is None:
                    await _sleep(delay)
                elif await _wait_or_wake(delay, wake):
                    # A manual reconnect skips this wait, but not the next one: a server that
                    # keeps closing at once still gets a wait on the following drop.
                    health.flap_backoff = initial_backoff
            health.flap_at = time.monotonic()
        else:
            health.flap_backoff = 0.0
    backoff = initial_backoff
    while True:
        for event in (wake, demand):
            if event is not None:
                event.clear()
        try:
            await attempt()
            health.mark_connected()
            logger.info("[%s] reconnected.", label)
            return True
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — frontera: un intento fallido se reintenta
            # Stable description only (#228): the exception text can carry server-provided
            # content and would otherwise end up in `last_error` (/admin) and the logs.
            reason = describe_error(e)
            health.mark_attempt_failed(reason)
            logger.warning(
                "[%s] reconnect attempt %d failed: %s", label, health.reconnect_attempts, reason
            )
            logger.debug(
                "[%s] reconnect traceback (no message): %s", label, traceback_no_message(e)
            )
            if demand is not None:
                # A demand that came during this attempt was answered by it: it must not start
                # the next one at once (attempts slower than the rate limit still may).
                demand.clear()

        if max_duration is not None and time.monotonic() - start >= max_duration:
            health.set_state(ConnectionState.DEGRADED)
            logger.warning("[%s] reconnect exhausted — DEGRADED.", label)
            return False

        if wake is None:
            await _sleep(backoff)
            backoff = min(backoff * 2, max_backoff)
        elif not await _wait_or_wake(backoff, wake, demand):
            backoff = min(backoff * 2, max_backoff)
        elif wake.is_set():
            backoff = initial_backoff
        # Woken by `demand` alone: one extra attempt, then the same backoff wait starts over.


class LazyBackoffGate:
    """Lazy backoff window for services with no persistent connection (TTS).

    `begin()` returns an attempt token, or None while the window from the last
    recorded failure hasn't elapsed. Attempts may overlap (concurrent turns), so
    outcomes are ordered by token instead of by completion time (issue #152) —
    everything is synchronous (no await between check and update), which is what
    makes it safe on the event loop without an `asyncio.Lock` held across IO:

    - a success always applies and makes every in-flight attempt started before
      it stale;
    - a failure applies only if its attempt started after the last recorded
      outcome; otherwise it belongs to the same outage (or predates a success)
      and must neither double the backoff again nor overwrite fresher state.
    """

    def __init__(self, initial_backoff: float, max_backoff: float) -> None:
        self.initial_backoff = initial_backoff
        self.max_backoff = max_backoff
        self.backoff = initial_backoff
        self.last_failure_at: float | None = None
        self._started = 0  # tokens handed out so far
        self._marker = 0  # `_started` at the last recorded outcome

    def begin(self) -> int | None:
        if (
            self.last_failure_at is not None
            and (time.monotonic() - self.last_failure_at) < self.backoff
        ):
            return None
        self._started += 1
        return self._started

    def record_failure(self, token: int) -> bool:
        """True if applied (the caller should record the error/state)."""
        if token <= self._marker:
            return False
        self._marker = self._started
        self.last_failure_at = time.monotonic()
        self.backoff = min(self.backoff * 2, self.max_backoff)
        return True

    def record_success(self) -> None:
        self._marker = max(self._marker, self._started)
        self.last_failure_at = None
        self.backoff = self.initial_backoff
