"""Stopping with the panel open (D1): uvicorn waits for every open response before the lifespan
shutdown, so the long-lived streams must end as soon as it starts stopping, not at their own
`STREAM_MAX_S` (25 s). Real uvicorn, real app, the default stream lifetimes."""

import http.client
import threading
import time

import pytest
import uvicorn

from fogar_gateway.cli.serve import GRACEFUL_SHUTDOWN_S
from fogar_gateway.core import server_exit
from fogar_gateway.main import app
from tests.integration.conftest import ADMIN_TOKEN, VALID_KEY, _configure_app_mocks

MACHINE = {"x-admin-token": ADMIN_TOKEN}
STREAMS = [
    ("/system/state/stream", MACHINE),
    ("/home/ha/stream", MACHINE),
    ("/events", {"authorization": f"Bearer {VALID_KEY}"}),
]


@pytest.fixture
def served(mock_registry, seed_client, monkeypatch):
    _configure_app_mocks(mock_registry, monkeypatch)
    config = uvicorn.Config(
        app, host="127.0.0.1", port=0, log_level="warning", loop="asyncio", lifespan="on",
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,  # as `fogar-gw serve`
    )
    srv = uvicorn.Server(config)
    # In a thread uvicorn installs no signal handlers: the app is told which server it is.
    monkeypatch.setattr(server_exit, "uvicorn_server", lambda: srv)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not srv.started:
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn did not start")
        time.sleep(0.01)
    yield srv, srv.servers[0].sockets[0].getsockname()[1], thread
    srv.should_exit = True
    thread.join(timeout=GRACEFUL_SHUTDOWN_S + 10)


def test_open_streams_end_when_the_server_starts_stopping(served):
    srv, port, thread = served
    opened: list[str] = []
    ended: dict[str, float] = {}

    def hold(path: str, headers: dict) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        assert resp.status == 200, (path, resp.status)
        resp.read1(4096)  # its first event: the generator is running
        opened.append(path)
        while resp.read1(4096):  # until the server ends it
            pass
        ended[path] = time.monotonic()
        conn.close()

    readers = [threading.Thread(target=hold, args=s, daemon=True) for s in STREAMS]
    for r in readers:
        r.start()
    deadline = time.monotonic() + 10
    while len(opened) < len(STREAMS):
        assert time.monotonic() < deadline, f"streams not open: {opened}"
        time.sleep(0.01)

    stop = time.monotonic()
    srv.should_exit = True  # what SIGTERM does
    thread.join(timeout=10)
    assert not thread.is_alive(), "uvicorn still waiting for the streams"
    for r in readers:
        r.join(timeout=5)
    assert set(ended) == {path for path, _ in STREAMS}
    assert max(ended.values()) - stop < 3, {p: round(t - stop, 2) for p, t in ended.items()}
