"""Whether OpenClaw keeps conversations apart, so that the household conversation may be served.

From the household conversation (the TV, where a guest may speak; Home Assistant) OpenClaw's own
`sessions_*` tools reach other people's private conversations unless `tools.sessions.visibility` is
`"self"` (docs/openclaw-protocol.md, "Isolation between agents, and between people"). The gateway reads
OpenClaw's real configuration, not whether an admin confirmed something, and keeps the answer: a turn
never waits for it, except the first one after starting or reconnecting. It reads it again when
OpenClaw says its configuration changed (`config.changed`), when the panel applies the isolation, on
every reconnection, and in the background when the answer is old.

Private conversations do not depend on it. A configuration that cannot be read (an old OpenClaw, a
failed read with no earlier answer) also stops the house, with its own code: in doubt, closed. With OpenClaw down nothing is
decided here (sending fails by itself)."""

import asyncio
import logging
import math
import time
from typing import Any, Final

from fogar_gateway.services.openclaw import closed_agents
from fogar_gateway.services.openclaw.client import (
    ORCHESTRATOR_UNAVAILABLE_ERROR,
    OrchestratorRequestError,
)
from fogar_gateway.services.openclaw.closed_agents import HomeIsolation
from fogar_gateway.services.reconnection import describe_error

logger = logging.getLogger(__name__)

# The stable codes a device sees (docs/client-protocol.md §9).
NOT_ISOLATED_ERROR: Final = "orchestrator_not_isolated"
ISOLATION_UNKNOWN_ERROR: Final = "orchestrator_isolation_unknown"
_CODES: Final[dict[HomeIsolation, str]] = {
    "not_isolated": NOT_ISOLATED_ERROR,
    "unknown": ISOLATION_UNKNOWN_ERROR,
}
FRESH_S: Final = 300.0  # an answer this old is read again, in the background
RETRY_S: Final = 10.0  # the same while the house is stopped: it comes back soon after a fix by hand
PENDING_S: Final = 2.0  # saved but not yet applied in OpenClaw: read again this soon


class HomeIsolationGuard:
    def __init__(self, openclaw: Any) -> None:
        self._openclaw = openclaw
        self.state: HomeIsolation | None = None  # None: not read yet (or OpenClaw came back)
        self._at = 0.0
        self._task: asyncio.Task | None = None
        self._again = False
        self._timer: asyncio.TimerHandle | None = None  # the one pending «read again soon»
        # `config.changed` notices, and how many of them a good read has seen: while one is unseen, a
        # failed read does not keep the old answer.
        self._changes = 0
        self._seen = 0

    async def refusal(self) -> str | None:
        """The code for a message of the household conversation, or None if it may go. Waits for a
        read only when there is no answer yet."""
        if self.state is None:
            await self.refresh()
        elif time.monotonic() - self._at > (FRESH_S if self.state == "isolated" else RETRY_S):
            self._read_again()
        return _CODES.get(self.state) if self.state is not None else None

    def changed(self) -> None:
        """OpenClaw says its configuration changed (`config.changed`): read it again in the background
        (keeping the answer meanwhile, unless that read fails)."""
        self._changes += 1
        self._read_again()

    def _read_again(self) -> None:
        """A read in the background. A read already running reads once more when it ends."""
        if self._task is not None and not self._task.done():
            self._again = True
            return
        self._task = asyncio.get_running_loop().create_task(self._reads(), name="home-isolation")

    def reconnected(self) -> None:
        """A new connection may be another OpenClaw, or the same one restarted with other settings."""
        self.state = None
        self._read_again()

    async def refresh(self) -> None:
        """Read it now (or wait for the read that is running)."""
        self._read_again()
        task = self._task
        if task is not None:
            await asyncio.shield(task)

    def set(self, state: HomeIsolation, *, applied: bool = True) -> None:
        """What a fresh read elsewhere found (`AgentSetup.isolation`/`isolate`, the saved configuration):
        the next turn uses it. Not applied yet: read again soon."""
        self._set(self._weigh(state, applied))

    def _weigh(self, saved: HomeIsolation, applied: bool) -> HomeIsolation:
        """`config.changed` arrives before OpenClaw applies what it saved, whatever changed. Saved but
        not applied only holds back the step from not isolated (or not known) to isolated: an isolated
        house whose saved configuration is still isolated stays so."""
        if applied:
            return saved
        self._soon()
        return "not_isolated" if saved == "isolated" and self.state != "isolated" else saved

    def _soon(self) -> None:
        if self._timer is None:
            self._timer = asyncio.get_running_loop().call_later(PENDING_S, self._due)

    def _due(self) -> None:
        self._timer = None
        self._read_again()

    def close(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._task is not None:
            self._task.cancel()

    async def _reads(self) -> None:
        while True:
            self._again = False
            await self._read()
            if not self._again:
                return

    async def _read(self) -> None:
        changes = self._changes
        try:
            payload = await self._openclaw.request("config.get", {})
        except OrchestratorRequestError as e:
            if str(e) == ORCHESTRATOR_UNAVAILABLE_ERROR and not e.timed_out:
                return  # without a connection there is nothing to serve; read again when it comes back
            # Also a read that timed out with the connection alive.
            logger.warning("hogar: no se pudo leer la configuración de OpenClaw (%s)", e)
            self._failed()
        except Exception as e:  # noqa: BLE001 — frontier
            logger.warning("hogar: no se pudo leer la configuración de OpenClaw (%s)", describe_error(e))
            self._failed()
        else:
            config = payload.get("config") if isinstance(payload, dict) else None
            info = self._openclaw.gateway_info
            saved = closed_agents.home_isolation(config, info.scopes if info is not None else None)
            self._seen = changes
            self._set(self._weigh(saved, _applied(payload)))

    def _failed(self) -> None:
        """A read that failed keeps the last answer that said something (read again on the next turn),
        unless OpenClaw said its configuration changed since the last good read; without one the house
        is not served: never without having seen the isolation, nor a change."""
        if self.state in ("isolated", "not_isolated") and self._seen == self._changes:
            self._at = -math.inf
        else:
            self._set("unknown")

    def _set(self, state: HomeIsolation) -> None:
        self._at = time.monotonic()
        if state == self.state:
            return
        self.state = state
        if state == "not_isolated":
            logger.warning(
                "hogar: OpenClaw deja leer otras conversaciones (tools.sessions.visibility no es «self»): "
                "la conversación del hogar no se atiende hasta aislarlo (panel, OpenClaw)"
            )
        elif state == "unknown":
            logger.warning(
                "hogar: no se sabe si OpenClaw aísla las conversaciones: la conversación del hogar no se atiende"
            )
        else:
            logger.info("hogar: OpenClaw aísla las conversaciones; la conversación del hogar se atiende")


def _applied(payload: Any) -> bool:
    """`config.get`'s `configRevisionHash` and `appliedConfigHash` (2026.12.5 already has them): only two
    texts that differ say «saved, not applied yet»; an OpenClaw without them counts as applied."""
    if not isinstance(payload, dict):
        return True
    saved, running = payload.get("configRevisionHash"), payload.get("appliedConfigHash")
    return not (isinstance(saved, str) and isinstance(running, str) and saved != running)
