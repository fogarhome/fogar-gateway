"""Auditoría 3.0 ronda 2, E-r2-1: a server that accepts (`ready`) and closes at once must
not drive a reconnect loop with no wait (~1000 connections/s before the fix). A connection
that dies younger than `STABLE_CONNECTION_S` waits a growing backoff from the second such
drop in a row (ronda 3, E-r3-1: the first one reconnects at once, so a lone cut does not
lose the phrase in flight); one that lasts reconnects straight away. Real `websockets`
servers on 127.0.0.1, port 0."""

import asyncio
import itertools
import json
import time
from unittest.mock import AsyncMock

import pytest
import websockets

from fogar_gateway.services.reconnection import (
    STABLE_CONNECTION_S,
    ConnectionState,
    ServiceHealth,
    reconnect_with_backoff,
)
from fogar_gateway.services.speech.ports import SttCallbacks, SttParams
from fogar_gateway.services.transcriber_reconnecting import ReconnectingTranscriberClient


def _wrap(port: int, **kw) -> ReconnectingTranscriberClient:
    cbs = SttCallbacks(
        on_transcription=AsyncMock(), on_warning=AsyncMock(),
        on_status=AsyncMock(), on_incomplete=AsyncMock(),
    )
    return ReconnectingTranscriberClient(
        url=f"127.0.0.1:{port}", client_id="c1", callbacks=cbs,
        params=SttParams(language="es", vad_threshold=0.0), **kw,
    )


async def _run_against(handler, seconds: float, **kw) -> list[float]:
    """Connection times (monotonic) seen by `handler` while the wrapper runs `seconds`."""
    times: list[float] = []

    async def counting(ws):
        times.append(time.monotonic())
        await handler(ws, len(times))

    async with websockets.serve(counting, "127.0.0.1", 0) as server:
        w = _wrap(server.sockets[0].getsockname()[1], **kw)
        await w.start()
        run = asyncio.create_task(w.run())
        try:
            await asyncio.sleep(seconds)
            assert not run.done()  # never DEGRADED within max_duration
        finally:
            await w.close()
            await asyncio.wait([run], timeout=2.0)
    return times


@pytest.mark.parametrize(("code", "hold"), [(1000, 0), (1001, 0), (1011, 0), (1001, 0.25)])
async def test_flapping_server_gets_growing_waits(code, hold):
    """The first early drop reconnects at once, the next ones wait a growing backoff.
    `hold` > initial_backoff: a server cutting just after a wait (review 1) still counts as
    a flap, since the bar is STABLE_CONNECTION_S, not initial_backoff."""

    async def handler(ws, _n):
        await ws.recv()  # start handshake
        await ws.send(json.dumps({"type": "ready", "protocol": 2, "session_id": "s"}))
        await asyncio.sleep(hold)
        await ws.close(code)

    times = await _run_against(handler, 2.0, initial_backoff=0.2, max_backoff=1.0)

    # Waits 0, 0.2, 0.4, 0.8 (+hold) -> connections near 0, 0, 0.2, 0.6, 1.4 s (thousands
    # before the fix).
    assert 3 <= len(times) <= 6
    gaps = [b - a for a, b in itertools.pairwise(times)]
    assert gaps[1] >= 0.15 + hold
    # gaps[0] is the reconnect with no wait: a slow machine can stretch it past the first backoff.
    assert all(later > earlier for earlier, later in itertools.pairwise(gaps[1:]))


async def test_connection_that_lasts_reconnects_at_once(monkeypatch):
    monkeypatch.setattr("fogar_gateway.services.reconnection.STABLE_CONNECTION_S", 0.3)
    closed_at: list[float] = []

    async def handler(ws, n):
        await ws.recv()
        await ws.send(json.dumps({"type": "ready", "protocol": 2, "session_id": f"s{n}"}))
        if n == 1:
            await asyncio.sleep(0.4)  # outlives STABLE_CONNECTION_S
            closed_at.append(time.monotonic())
            await ws.close(1001)
        else:
            await ws.wait_closed()

    times = await _run_against(handler, 0.8, initial_backoff=0.2, max_backoff=1.0)

    assert len(times) == 2
    assert times[1] - closed_at[0] < 0.15  # no flap wait


async def test_lasting_connection_resets_the_flap_backoff(monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(d):
        sleeps.append(d)

    monkeypatch.setattr("fogar_gateway.services.reconnection._sleep", fake_sleep)
    h = ServiceHealth("x", ConnectionState.RECONNECTING)
    h.mark_connected()

    async def ok() -> None:
        return None

    async def reconnect() -> None:
        await reconnect_with_backoff(
            ok, h, initial_backoff=1.0, max_backoff=4.0, max_duration=None, label="x"
        )

    for _ in range(5):  # each reconnect "dies" at once: mark_connected was just now
        await reconnect()
    assert sleeps == [1.0, 2.0, 4.0, 4.0]  # the first early drop does not wait (E-r3-1)

    h.connected_mono = time.monotonic() - STABLE_CONNECTION_S - 1  # this one lasted
    await reconnect()
    h.connected_mono = time.monotonic()
    await reconnect()
    await reconnect()
    assert sleeps == [1.0, 2.0, 4.0, 4.0, 1.0]


async def test_reopen_long_after_a_flap_starts_clean(monkeypatch):
    """Review 2: a healthy reopen outside the loop (ElevenLabs per phrase, OpenClaw connect())
    must not leave a later early drop with the doubled wait."""
    sleeps: list[float] = []

    async def fake_sleep(d):
        sleeps.append(d)

    monkeypatch.setattr("fogar_gateway.services.reconnection._sleep", fake_sleep)
    h = ServiceHealth("x", ConnectionState.RECONNECTING)
    h.mark_connected()

    async def ok() -> None:
        return None

    async def reconnect() -> None:
        await reconnect_with_backoff(
            ok, h, initial_backoff=1.0, max_backoff=8.0, max_duration=None, label="x"
        )

    for _ in range(4):
        await reconnect()
    assert sleeps == [1.0, 2.0, 4.0]
    assert h.flap_backoff == 8.0  # the connect right after a flap wait keeps it

    h.flap_at = time.monotonic() - STABLE_CONNECTION_S - 1
    h.mark_connected()  # direct reopen, long after the last flap
    await reconnect()
    await reconnect()
    assert sleeps == [1.0, 2.0, 4.0, 1.0]


async def test_flap_wait_counts_towards_max_duration(monkeypatch):
    """Review 3: with the flap wait as long as max_duration, one failed attempt degrades."""
    monkeypatch.setattr("fogar_gateway.services.reconnection._sleep", asyncio.sleep)
    h = ServiceHealth("x", ConnectionState.RECONNECTING)
    h.mark_connected()
    h.flap_backoff = 0.2  # a second early drop in a row

    async def fail() -> None:
        raise OSError

    ok = await reconnect_with_backoff(
        fail, h, initial_backoff=0.2, max_backoff=1.0, max_duration=0.2, label="x"
    )
    assert ok is False
    assert h.state == ConnectionState.DEGRADED
    assert h.reconnect_attempts == 1


async def test_wake_during_flap_wait_resets_it():
    """Review 4: a wake (trigger_reconnect, direct connect) ends the wait; the next early drop
    still waits initial_backoff (no two free reconnects against a server closing at once)."""
    h = ServiceHealth("x", ConnectionState.RECONNECTING)
    h.mark_connected()
    h.flap_backoff = 30.0
    wake = asyncio.Event()

    async def ok() -> None:
        return None

    task = asyncio.create_task(reconnect_with_backoff(
        ok, h, initial_backoff=1.0, max_backoff=60.0, max_duration=None, label="x", wake=wake
    ))
    await asyncio.sleep(0.05)
    assert not task.done()
    wake.set()
    assert await asyncio.wait_for(task, 1.0) is True
    assert h.flap_backoff == 1.0


async def test_demand_ends_the_backoff_wait_but_not_the_flap_wait():
    """CI2: a device waiting (`demand`) cuts the backoff after a failed attempt, but never the
    wait after an early drop: insisting devices cannot turn a server that accepts and closes
    into a reconnect storm; only `wake` (trigger_reconnect, direct connect) skips that wait."""
    h = ServiceHealth("x", ConnectionState.RECONNECTING)
    h.mark_connected()
    h.flap_backoff = 30.0
    wake, demand = asyncio.Event(), asyncio.Event()
    attempts: list[float] = []

    async def fails_once() -> None:
        attempts.append(time.monotonic())
        if len(attempts) == 1:
            raise OSError("refused")

    task = asyncio.create_task(reconnect_with_backoff(
        fails_once, h, initial_backoff=30.0, max_backoff=60.0, max_duration=None, label="x",
        wake=wake, demand=demand,
    ))
    demand.set()
    await asyncio.sleep(0.05)
    assert attempts == []  # still in the flap wait
    wake.set()
    await asyncio.sleep(0.05)
    assert len(attempts) == 1  # failed: now the 30 s backoff wait
    demand.set()
    assert await asyncio.wait_for(task, 1.0) is True
    assert len(attempts) == 2


async def test_demand_adds_an_attempt_without_touching_the_backoff(monkeypatch):
    """CI2: a device's demand ends the current wait but neither doubles nor resets the backoff
    (only `wake` resets it), so insisting devices add one attempt per window and no more."""
    sleeps: list[float] = []

    async def fake_sleep(d):
        sleeps.append(d)
        if len(sleeps) > 3:
            await asyncio.Event().wait()  # from the 4th wait on, only an event ends it

    monkeypatch.setattr("fogar_gateway.services.reconnection._sleep", fake_sleep)
    h = ServiceHealth("x", ConnectionState.RECONNECTING)
    wake, demand = asyncio.Event(), asyncio.Event()

    async def fails() -> None:
        raise OSError("refused")

    task = asyncio.create_task(reconnect_with_backoff(
        fails, h, initial_backoff=1.0, max_backoff=60.0, max_duration=None, label="x",
        wake=wake, demand=demand,
    ))
    try:
        await _until(lambda: len(sleeps) == 4)
        demand.set()
        await _until(lambda: len(sleeps) == 5)
        wake.set()
        await _until(lambda: len(sleeps) == 6)
    finally:
        task.cancel()
        await asyncio.wait([task])
    assert sleeps == [1.0, 2.0, 4.0, 8.0, 8.0, 1.0]
    assert h.reconnect_attempts == 6




async def _until(cond, timeout=3.0):
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


def _fogar_handler(script):
    """fogar-transcriber (protocol 2): `ready`, a partial on the first audio, and on every
    `commit` one final, keeping the connection open. `script(n)` says how connection n
    behaves: "cut_on_audio", "cut_on_commit", "cut_after_commit" (cuts on the first audio
    after a commit), "cut_idle" (closes 1011 right after `ready`), "slow_ready" (`ready` after
    0.3 s), "incomplete" (first final with complete=false) or None (normal)."""
    state = {"conns": 0, "audio": {}, "commits": {}, "connected_at": [], "cut_at": []}

    async def handler(ws):
        state["conns"] += 1
        n = state["conns"]
        state["connected_at"].append(time.monotonic())
        state["audio"][n] = 0
        state["commits"][n] = 0
        await ws.recv()  # start handshake
        if script(n) == "slow_ready":
            await asyncio.sleep(0.3)
        await ws.send(json.dumps({"type": "ready", "protocol": 2, "session_id": f"s{n}"}))
        if script(n) == "cut_idle":
            await asyncio.sleep(0.05)
            await ws.close(1011)
            return
        async for msg in ws:
            if isinstance(msg, bytes):
                if script(n) == "cut_on_audio" or (
                    script(n) == "cut_after_commit" and state["commits"][n]
                ):
                    state["cut_at"].append(time.monotonic())
                    await ws.close(1011)  # transient server error mid-phrase
                    return
                state["audio"][n] += 1
                if state["audio"][n] == 1:
                    await ws.send(json.dumps(
                        {"type": "partial", "utterance": 1, "text": "parcial"}
                    ))
            elif json.loads(msg).get("type") == "commit":
                state["commits"][n] += 1
                if script(n) == "cut_on_commit":
                    await ws.close(1011)
                    return
                final = {"type": "final", "utterance": 1, "text": f"frase {n}", "complete": True}
                if script(n) == "incomplete" and state["commits"][n] == 1:
                    final |= {"complete": False, "reason": "gpu_saturated"}
                await ws.send(json.dumps(final))  # the connection stays open

    return handler, state


async def _phrase(w, frames: int) -> None:
    for _ in range(frames):  # 20 ms frames, then commit
        await w.send_audio(b"\0" * 640)
        await asyncio.sleep(0.02)
    await w.send_end()


def _finals(w) -> list[str]:
    return [c.args[0] for c in w._callbacks.on_transcription.await_args_list if c.args[1]]


async def test_cut_mid_phrase_withholds_the_truncated_final():
    """E-r3-1 and its review: one 1011 while the user speaks, healthy server afterwards, default
    backoffs. The reconnect is immediate, so the tail of the phrase reaches the new connection,
    but its final lacks the head ("no enciendas…" -> "enciendas…"): it is withheld and the
    client is told to repeat. The next phrase goes through normally."""
    handler, st = _fogar_handler({1: "cut_on_audio", 2: "incomplete"}.get)
    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        w = _wrap(server.sockets[0].getsockname()[1])
        await w.start()
        run = asyncio.create_task(w.run())
        try:
            await _phrase(w, 40)
            await _until(lambda: w._callbacks.on_warning.await_count)
            w._callbacks.on_warning.assert_awaited_once_with("phrase_interrupted", None)
            # One incomplete per phrase: the final's own complete=false is not reported twice.
            w._callbacks.on_incomplete.assert_awaited_once_with("phrase_interrupted")
            assert st["audio"][2] >= 20  # the reconnect did not wait: the tail got through
            w._callbacks.on_transcription.assert_not_awaited()  # nor its partials

            await _phrase(w, 5)  # same connection: protocol 2 does not reopen between phrases
            await _until(lambda: _finals(w))
            assert _finals(w) == ["frase 2"]
            assert st["conns"] == 2
            assert w._callbacks.on_warning.await_count == 1
        finally:
            await w.close()
            await asyncio.wait([run], timeout=2.0)


async def test_cut_after_commit_reports_the_phrase_at_once():
    """Cut after our `commit`, before the final: nothing of the phrase reaches the new connection,
    so the warning goes out right away and the next phrase is not withheld."""
    handler, st = _fogar_handler(lambda n: "cut_on_commit" if n == 1 else None)
    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        w = _wrap(server.sockets[0].getsockname()[1])
        await w.start()
        run = asyncio.create_task(w.run())
        try:
            await _phrase(w, 5)
            await _until(lambda: w._callbacks.on_warning.await_count and st["conns"] == 2
                         and w.state == ConnectionState.CONNECTED)
            w._callbacks.on_warning.assert_awaited_once_with("phrase_interrupted", None)
            await _phrase(w, 5)
            await _until(lambda: _finals(w))
            assert _finals(w) == ["frase 2"]
        finally:
            await w.close()
            await asyncio.wait([run], timeout=2.0)



async def test_commit_dropped_in_the_gap_closes_the_phrase():
    """Review 2, case 1: send_audio sees the dead socket before the listen loop does and the
    `commit` lands in that gap. The `commit` is dropped, so the warning goes out at once and
    nothing is left armed: the next good phrase is delivered."""
    handler, st = _fogar_handler(lambda n: "cut_on_audio" if n == 1 else None)
    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        w = _wrap(server.sockets[0].getsockname()[1])
        await w.start()
        await w.send_audio(b"\0" * 640)  # the server cuts on it
        await _until(lambda: w._client.ws.state.name == "CLOSED")
        await w.send_audio(b"\0" * 640)  # sees the dead socket first
        await w.send_end()  # the commit; before run() notices the drop
        w._callbacks.on_warning.assert_awaited_once_with("phrase_interrupted", None)
        run = asyncio.create_task(w.run())
        try:
            await _until(lambda: st["conns"] == 2 and w.state == ConnectionState.CONNECTED)
            await _phrase(w, 5)
            await _until(lambda: _finals(w))
            assert _finals(w) == ["frase 2"]
            assert w._callbacks.on_warning.await_count == 1
        finally:
            await w.close()
            await asyncio.wait([run], timeout=2.0)


async def test_reconnect_landing_mid_phrase_withholds_its_final():
    """Review 2, case 2: cut while idle, and the reconnect completes while the user speaks.
    The frames sent before it were dropped, so the final lacks its head: withheld. The next
    phrase is delivered."""
    handler, st = _fogar_handler({1: "cut_idle", 2: "slow_ready"}.get)
    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        w = _wrap(server.sockets[0].getsockname()[1])
        await w.start()
        run = asyncio.create_task(w.run())
        try:
            await _until(lambda: st["conns"] == 2)  # reconnecting, `ready` still 0.3 s away
            await _phrase(w, 30)
            await _until(lambda: w._callbacks.on_warning.await_count)
            w._callbacks.on_warning.assert_awaited_once_with("phrase_interrupted", None)
            assert st["audio"][2] >= 5  # part of the phrase did reach the new connection
            w._callbacks.on_transcription.assert_not_awaited()

            await _phrase(w, 5)  # same connection
            await _until(lambda: _finals(w))
            assert _finals(w) == ["frase 2"]
        finally:
            await w.close()
            await asyncio.wait([run], timeout=2.0)


async def test_lone_cuts_between_normal_phrases_do_not_add_up(monkeypatch):
    """Review point 2: cut -> normal phrase -> cut. The connection that carried the phrase
    outlived STABLE_CONNECTION_S, so it is not a flap and the second cut also reconnects at
    once (1 s before). In protocol 2 it is the connection's age that resets the backoff, not
    a reopen per phrase."""
    monkeypatch.setattr("fogar_gateway.services.reconnection.STABLE_CONNECTION_S", 0.3)
    handler, st = _fogar_handler({1: "cut_on_audio", 2: "cut_after_commit"}.get)
    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        w = _wrap(server.sockets[0].getsockname()[1])
        await w.start()
        run = asyncio.create_task(w.run())
        try:
            await w.send_audio(b"\0" * 640)  # cut 1
            await _until(lambda: st["conns"] == 2 and w.state == ConnectionState.CONNECTED)
            await _phrase(w, 3)  # its final is withheld (truncated)
            await _until(lambda: w._callbacks.on_warning.await_count)
            await asyncio.sleep(0.35)  # the connection outlives STABLE_CONNECTION_S
            await w.send_audio(b"\0" * 640)  # cut 2
            await _until(lambda: st["conns"] == 3)
            assert st["connected_at"][2] - st["cut_at"][1] < 0.5
        finally:
            await w.close()
            await asyncio.wait([run], timeout=2.0)


async def test_server_closing_after_ready_still_backs_off():
    """E-r2-1: `ready` and a close 0.1 s later. The second connect is immediate, then waits of
    0.1 s, 0.2 s, 0.4 s... (≈1000 connections/s without protection)."""

    async def handler(ws, _n):
        await ws.recv()
        await ws.send(json.dumps({"type": "ready", "protocol": 2, "session_id": "s"}))
        await asyncio.sleep(0.1)
        await ws.close(1011)

    times = await _run_against(handler, 2.0, initial_backoff=0.1)

    # Connections near 0, 0.1, 0.3, 0.6, 1.1, 1.9 s.
    assert 4 <= len(times) <= 7
    gaps = [b - a for a, b in itertools.pairwise(times)]
    assert gaps[0] < 0.18  # hold only, no wait
    assert all(later > earlier for earlier, later in itertools.pairwise(gaps))


async def test_demand_during_a_failed_attempt_does_not_chain_another(monkeypatch):
    """CI2 review (O2): a demand that arrives while a slow attempt is in flight is answered by
    that attempt; when it fails the loop waits its backoff instead of retrying at once."""
    sleeps: list[float] = []

    async def pending_sleep(d):
        sleeps.append(d)
        await asyncio.Event().wait()

    monkeypatch.setattr("fogar_gateway.services.reconnection._sleep", pending_sleep)
    h = ServiceHealth("x", ConnectionState.RECONNECTING)
    wake, demand = asyncio.Event(), asyncio.Event()
    started, release = asyncio.Event(), asyncio.Event()
    attempts = 0

    async def slow_fail() -> None:
        nonlocal attempts
        attempts += 1
        started.set()
        await release.wait()
        raise OSError("timed out")

    task = asyncio.create_task(reconnect_with_backoff(
        slow_fail, h, initial_backoff=1.0, max_backoff=60.0, max_duration=None, label="x",
        wake=wake, demand=demand,
    ))
    try:
        await asyncio.wait_for(started.wait(), 1.0)
        demand.set()  # a device asks while the attempt is in flight
        release.set()
        await _until(lambda: len(sleeps) == 1)
        await asyncio.sleep(0.05)
        assert attempts == 1  # waiting its backoff, no back-to-back attempt
        demand.set()  # a later demand still ends the wait
        await _until(lambda: attempts == 2)
    finally:
        task.cancel()
        await asyncio.wait([task])
