"""Telling the app that the uvicorn serving it has started to stop.

uvicorn does not tell the requests in flight that it is stopping: on SIGTERM it stops accepting,
waits for every open response to finish (up to `--timeout-graceful-shutdown`) and only then runs
the lifespan shutdown. A long-lived stream (the panel's SSE: `/system/state/stream`, `/events`,
`/home/ha/stream`) would hold the stop until its own end (25 s; `/home/ha/stream` 600 s; D1).
`watch` polls the serving `Server` and, from the moment it is exiting, calls `on_exit` every `POLL_S` (a stream
opened in the meantime is cut too) until the lifespan cancels it.
"""

import asyncio
import signal
from collections.abc import Callable
from typing import Any

POLL_S = 0.2  # uvicorn itself looks at `should_exit` every 0.1 s


def uvicorn_server() -> Any | None:
    """The uvicorn `Server` serving this process, or None if not known.

    The lifespan scope does not carry it, but while it serves, uvicorn's signal handlers are
    methods of its `Server`. Valid for `fogar-gw serve` and `uvicorn …`; uvicorn in a thread
    other than the main one installs no handlers (None)."""
    for sig in (signal.SIGTERM, signal.SIGINT):
        server = getattr(signal.getsignal(sig), "__self__", None)
        if getattr(server, "config", None) is not None:
            return server
    return None


async def watch(on_exit: Callable[[], None]) -> None:
    """Calls `on_exit` every `POLL_S` once the server is exiting; returns at once without one."""
    server = uvicorn_server()
    if server is None:
        return
    while True:  # polled: uvicorn only has a flag, no event to await
        if getattr(server, "should_exit", False):
            on_exit()
        await asyncio.sleep(POLL_S)
