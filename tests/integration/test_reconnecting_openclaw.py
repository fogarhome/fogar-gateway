import asyncio
from unittest.mock import AsyncMock

import pytest

from fogar_gateway.services.channel import ChannelHub
from fogar_gateway.services.openclaw.client import OpenClawClient
from fogar_gateway.services.openclaw.models import GatewayInfo
from fogar_gateway.services.openclaw.reconnecting import ReconnectingOpenClawClient
from fogar_gateway.services.orchestration import OrchestratorError
from fogar_gateway.services.reconnection import ConnectionState


def make_mock_client(gateway_info=None):
    client = AsyncMock(spec=OpenClawClient)
    client.gateway_info = gateway_info
    client.on_disconnect = None

    async def fake_connect():
        if gateway_info:
            client.gateway_info = gateway_info
        return gateway_info

    client.connect.side_effect = fake_connect
    client.send.return_value = "run-1"
    return client


GATEWAY_INFO = GatewayInfo(
    default_agent_id="main",
        tick_interval_ms=30000,
    max_payload=26214400,
)


@pytest.mark.asyncio
async def test_connect_sets_connected_state():
    inner = make_mock_client(GATEWAY_INFO)
    roc = ReconnectingOpenClawClient(inner, "test")
    await roc.connect()
    assert roc.state == ConnectionState.CONNECTED
    assert roc.gateway_info is GATEWAY_INFO


@pytest.mark.asyncio
async def test_send_delegates():
    inner = make_mock_client(GATEWAY_INFO)
    roc = ReconnectingOpenClawClient(inner, "test")
    await roc.connect()
    assert await roc.send("hello", "agent:main:u") == "run-1"
    inner.send.assert_awaited_once_with("hello", "agent:main:u", queue_mode=None, attachments=())


@pytest.mark.asyncio
async def test_send_when_not_connected_raises_unavailable():
    inner = make_mock_client(GATEWAY_INFO)
    roc = ReconnectingOpenClawClient(inner, "test")
    # NOT calling connect() first
    with pytest.raises(OrchestratorError, match=r"^orchestrator_unavailable$"):
        await roc.send("hello", "agent:main:u")
    inner.send.assert_not_called()


@pytest.mark.asyncio
async def test_disconnect_triggers_reconnect():
    inner = make_mock_client(GATEWAY_INFO)
    # The drop comes right after connecting: the flap guard (E-r2-1) lets the first such drop
    # reconnect at once (E-r3-1); a short backoff keeps any retry inside the 50 ms window.
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=0.01)
    await roc.connect()
    inner.on_disconnect()  # simulate disconnect via the callback we assigned
    await asyncio.sleep(0.05)
    assert inner.connect.call_count >= 2  # initial + at least one retry


def _down_inner():
    inner = AsyncMock(spec=OpenClawClient)
    inner.on_disconnect = None
    inner.gateway_info = None
    inner.connect.side_effect = RuntimeError("refused")
    return inner


@pytest.mark.asyncio
async def test_outage_never_exhausts_and_stays_reconnecting():
    """#272: one endless loop — no exhaustion, no DEGRADED, no second retry layer."""
    inner = _down_inner()
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=0.01, max_backoff=0.02)
    await roc.connect()  # fails -> starts the loop
    await asyncio.sleep(0.3)
    assert roc.state == ConnectionState.RECONNECTING
    assert inner.connect.call_count > 5
    assert not roc._reconnect_task.done()
    inner.connect.side_effect = None
    inner.connect.return_value = GATEWAY_INFO
    await asyncio.sleep(0.1)
    assert roc.state == ConnectionState.CONNECTED
    await roc.close()


async def _until(cond, steps=500):
    for _ in range(steps):
        if cond():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition not reached")


@pytest.mark.asyncio
async def test_backoff_doubles_and_is_capped(monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(d):
        sleeps.append(d)
        await asyncio.sleep(0)

    monkeypatch.setattr("fogar_gateway.services.reconnection._sleep", fake_sleep)
    inner = _down_inner()
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=1.0, max_backoff=8.0)
    roc._ensure_loop()
    await _until(lambda: len(sleeps) >= 7)
    await roc.close()

    assert sleeps[:7] == [1.0, 2.0, 4.0, 8.0, 8.0, 8.0, 8.0]


@pytest.mark.asyncio
async def test_probes_while_reconnecting_do_not_add_tasks_and_wake_at_most_once():
    """CI2: plain pings (/ready) add no attempt; device pings and sends wake the loop at most
    once per DEMAND_WAKE_S, however many there are."""
    inner = _down_inner()
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=60.0, max_backoff=60.0)
    await roc.connect()
    await asyncio.sleep(0.01)
    calls = inner.connect.call_count
    task = roc._reconnect_task

    for _ in range(100):
        await roc.ping()
    await asyncio.sleep(0.01)
    assert inner.connect.call_count == calls

    for _ in range(100):
        await roc.ping(wake=True)
        with pytest.raises(OrchestratorError):
            await roc.send("x", "agent:main:u")
    await asyncio.sleep(0.01)

    assert inner.connect.call_count == calls + 1
    assert roc._reconnect_task is task
    await roc.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["ping", "send"])
async def test_a_waiting_device_ends_the_backoff_wait(via):
    """CI2: OpenClaw is back while the loop sleeps 60 s; a device's health check or chat send
    gets its unavailable as before, but the loop retries now instead of after the wait."""
    inner = _down_inner()
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=60.0, max_backoff=60.0)
    await roc.connect()  # fails; the loop now waits 60 s
    await asyncio.sleep(0.01)
    inner.connect.side_effect = None
    inner.connect.return_value = GATEWAY_INFO

    if via == "ping":
        assert await roc.ping(wake=True) is False
    else:
        with pytest.raises(OrchestratorError, match=r"^orchestrator_unavailable$"):
            await roc.send("x", "agent:main:u")
    await _until(lambda: roc.state == ConnectionState.CONNECTED)
    await roc.close()


@pytest.mark.asyncio
async def test_demand_wakes_again_once_the_window_passes(monkeypatch):
    monkeypatch.setattr("fogar_gateway.services.openclaw.reconnecting.DEMAND_WAKE_S", 0.05)
    inner = _down_inner()
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=60.0, max_backoff=60.0)
    await roc.connect()
    await asyncio.sleep(0.01)
    calls = inner.connect.call_count

    await roc.ping(wake=True)
    await roc.ping(wake=True)
    await _until(lambda: inner.connect.call_count == calls + 1)
    await asyncio.sleep(0.06)
    await roc.ping(wake=True)
    await _until(lambda: inner.connect.call_count == calls + 2)
    await asyncio.sleep(0.01)
    assert inner.connect.call_count == calls + 2
    await roc.close()


@pytest.mark.asyncio
async def test_ready_probe_does_not_wake_the_loop():
    """CI2: /ready is public, so it must not make the gateway reconnect to OpenClaw."""
    from types import SimpleNamespace

    from fastapi import Response

    from fogar_gateway.api.health_routes import ready

    inner = _down_inner()
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=60.0, max_backoff=60.0)
    await roc.connect()
    await asyncio.sleep(0.01)
    calls = inner.connect.call_count
    inner.connect.side_effect = None
    inner.connect.return_value = GATEWAY_INFO
    probe = AsyncMock(return_value=True)
    speech = SimpleNamespace(
        stt=SimpleNamespace(name="fogar", probe=probe), tts=SimpleNamespace(name="fogar", probe=probe)
    )
    state = SimpleNamespace(openclaw=roc, speech=speech)
    response = Response()

    body = await ready(SimpleNamespace(app=SimpleNamespace(state=state)), response)
    await asyncio.sleep(0.05)

    assert (response.status_code, body["services"]["orchestrator"]) == (503, "unavailable")
    assert inner.connect.call_count == calls
    assert roc.state == ConnectionState.RECONNECTING
    await roc.close()


@pytest.mark.asyncio
async def test_trigger_reconnect_cancels_the_wait_and_retries_now():
    inner = _down_inner()
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=60.0, max_backoff=60.0)
    await roc.connect()  # fails; the loop now waits 60 s
    await asyncio.sleep(0.01)
    calls = inner.connect.call_count
    inner.connect.side_effect = None
    inner.connect.return_value = GATEWAY_INFO

    assert roc.trigger_reconnect() is True
    await asyncio.sleep(0.05)

    assert roc.state == ConnectionState.CONNECTED
    assert inner.connect.call_count == calls + 1
    await roc.close()


@pytest.mark.asyncio
async def test_trigger_reconnect_resets_backoff(monkeypatch):
    sleeps: list[float] = []

    async def pending_sleep(d):
        sleeps.append(d)
        await asyncio.Event().wait()  # only a wake-up ends the wait

    monkeypatch.setattr("fogar_gateway.services.reconnection._sleep", pending_sleep)
    inner = _down_inner()
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=1.0, max_backoff=60.0)
    roc._ensure_loop()
    await _until(lambda: len(sleeps) == 1)
    roc.trigger_reconnect()
    await _until(lambda: len(sleeps) == 2)
    roc.trigger_reconnect()
    await _until(lambda: len(sleeps) == 3)
    await roc.close()

    assert sleeps == [1.0, 1.0, 1.0]  # never doubled: each request resets the backoff


@pytest.mark.asyncio
async def test_trigger_reconnect_is_a_noop_while_connected():
    inner = make_mock_client(GATEWAY_INFO)
    roc = ReconnectingOpenClawClient(inner, "test")
    await roc.connect()
    assert roc.trigger_reconnect() is False
    await asyncio.sleep(0.02)
    assert roc.state == ConnectionState.CONNECTED
    assert inner.connect.call_count == 1
    await roc.close()
    assert roc.trigger_reconnect() is False


@pytest.mark.asyncio
async def test_drop_after_direct_connect_while_loop_sleeps_still_reconnects(monkeypatch):
    """A direct connect() succeeds while the loop sleeps in its backoff and the socket drops
    right after: the service must not end up CONNECTED on a dead socket."""

    async def pending_sleep(d):
        await asyncio.Event().wait()

    monkeypatch.setattr("fogar_gateway.services.reconnection._sleep", pending_sleep)
    inner = _down_inner()
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=1.0, max_backoff=60.0)
    await roc.connect()  # fails: the loop is now sleeping
    await asyncio.sleep(0.01)
    loop_task = roc._reconnect_task
    assert not loop_task.done()

    inner.connect.side_effect = None
    inner.connect.return_value = GATEWAY_INFO
    await roc.connect()  # direct success
    assert roc.state == ConnectionState.CONNECTED
    calls = inner.connect.call_count
    inner.on_disconnect()  # drop before the old loop has woken up
    assert roc.state == ConnectionState.RECONNECTING

    await _until(lambda: inner.connect.call_count == calls + 1 and loop_task.done())
    assert roc.state == ConnectionState.CONNECTED  # reconnected for real, loop ended
    await roc.close()


@pytest.mark.asyncio
async def test_direct_connect_success_ends_a_sleeping_loop(monkeypatch):
    async def pending_sleep(d):
        await asyncio.Event().wait()

    monkeypatch.setattr("fogar_gateway.services.reconnection._sleep", pending_sleep)
    inner = _down_inner()
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=1.0, max_backoff=60.0)
    await roc.connect()
    await asyncio.sleep(0.01)
    loop_task = roc._reconnect_task
    inner.connect.side_effect = None
    inner.connect.return_value = GATEWAY_INFO
    await roc.connect()
    await _until(loop_task.done)
    assert roc.state == ConnectionState.CONNECTED
    await roc.close()


@pytest.mark.asyncio
async def test_any_connect_failure_is_one_more_failed_attempt():
    """A future «pairing required» error from connect() is just another failure."""

    class PairingRequired(Exception):
        stable_code = "pairing_required"

    inner = _down_inner()
    inner.connect.side_effect = [PairingRequired("secret text"), OSError("x"), GATEWAY_INFO]
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=0.01)
    await roc.connect()
    assert roc.status().last_error == "pairing_required"
    await asyncio.sleep(0.1)
    assert roc.state == ConnectionState.CONNECTED
    assert roc.status().last_error is None
    await roc.close()


@pytest.mark.asyncio
async def test_close_stops_the_loop_for_good():
    inner = _down_inner()
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=0.01, max_backoff=0.02)
    await roc.connect()
    task = roc._reconnect_task
    await roc.close()
    assert task.done()
    calls = inner.connect.call_count
    roc.trigger_reconnect()
    await asyncio.sleep(0.1)
    assert inner.connect.call_count == calls


@pytest.mark.asyncio
async def test_close_cancels_a_long_backoff_wait_quickly():
    inner = _down_inner()
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=60.0, max_backoff=60.0)
    await roc.connect()
    await asyncio.sleep(0.01)
    async with asyncio.timeout(1):
        await roc.close()
    assert roc._reconnect_task.done()


@pytest.mark.asyncio
async def test_trigger_reconnect_connects_without_blocking():
    """Issue #103: trigger_reconnect() returns immediately; the connect runs in the loop."""
    inner = make_mock_client(GATEWAY_INFO)
    roc = ReconnectingOpenClawClient(inner, "test")

    roc.trigger_reconnect()

    assert roc.state == ConnectionState.RECONNECTING
    await asyncio.sleep(0.05)
    assert roc.state == ConnectionState.CONNECTED
    assert inner.connect.call_count == 1


@pytest.mark.asyncio
async def test_reconnect_loop_success_clears_last_error():
    """Issue #104: a successful reconnect via the background _reconnect_loop()
    (not the initial connect()) must clear _last_error — otherwise status()
    keeps reporting a stale error from before the drop even though the
    service is healthy again right now."""
    inner = AsyncMock(spec=OpenClawClient)
    inner.on_disconnect = None
    inner.gateway_info = None
    inner.connect.side_effect = [RuntimeError("refused"), GATEWAY_INFO]

    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=0.01)

    await roc._reconnect_loop()

    assert roc.state == ConnectionState.CONNECTED
    assert roc.status().last_error is None


@pytest.mark.asyncio
async def test_trigger_reconnect_coalesces_with_in_flight_attempt():
    """A trigger racing an attempt already in flight must not spawn a second connect()."""
    connect_started = asyncio.Event()
    release_connect = asyncio.Event()

    inner = AsyncMock(spec=OpenClawClient)
    inner.on_disconnect = None
    inner.gateway_info = None

    async def slow_connect():
        connect_started.set()
        await release_connect.wait()
        return GATEWAY_INFO

    inner.connect.side_effect = slow_connect

    roc = ReconnectingOpenClawClient(inner, "test")
    roc.trigger_reconnect()
    await connect_started.wait()  # background loop is now mid-attempt

    roc.trigger_reconnect()

    assert inner.connect.call_count == 1  # no duplicate attempt spawned

    release_connect.set()
    await asyncio.sleep(0.05)
    assert roc.state == ConnectionState.CONNECTED
    assert inner.connect.call_count == 1


class _SlowToStopWS:
    """Socket del que el listener tarda en soltar al cancelarlo (cierre en curso)."""

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)
            raise

    async def close(self):
        pass


async def test_close_does_not_hang_when_cancel_lands_inside_connect(monkeypatch):
    """G-52 (#221): si la cancelación de close() cae dentro del connect() de la reconexión
    (mientras desmonta el listener anterior), no se pierde. Antes el listener se tragaba
    su cancelación, el bucle seguía reintentando y close() esperaba hasta max_duration."""
    from fogar_gateway.services.openclaw.dispatcher import FrameDispatcher
    from fogar_gateway.services.openclaw.registry import TurnRegistry

    turns = TurnRegistry()
    inner = OpenClawClient("127.0.0.1", 1, "t", turns, FrameDispatcher(turns, ChannelHub()))
    inner._ws = _SlowToStopWS()
    inner._listener_task = asyncio.create_task(inner._listen())
    await asyncio.sleep(0)

    async def refused(*_a, **_k):
        raise OSError("refused")

    monkeypatch.setattr("websockets.connect", refused)
    roc = ReconnectingOpenClawClient(inner, "test", initial_backoff=0.01)
    roc._ensure_loop()
    await asyncio.sleep(0.01)  # la reconexión está en connect() → _cancel_and_close()

    closer = asyncio.create_task(roc.close())
    await asyncio.wait({closer}, timeout=1.0)
    try:
        assert closer.done(), "close() se quedó esperando a la reconexión"
        assert roc._reconnect_task.done()
    finally:
        roc._reconnect_task.cancel()
        await asyncio.wait({closer}, timeout=1.0)


async def test_after_close_nothing_starts_a_reconnect():
    """G-52 (#221): tras close(), ni ping(), ni send(), ni una caída avisada por el cliente
    interno vuelven a crear la tarea de reconexión."""
    inner = make_mock_client(GATEWAY_INFO)
    roc = ReconnectingOpenClawClient(inner, "test")  # sin connect(): DEGRADED
    await roc.close()

    assert await roc.ping() is False
    with pytest.raises(OrchestratorError, match=r"^orchestrator_unavailable$"):
        await roc.send("hola", "agent:main:u")
    inner.on_disconnect()
    roc.trigger_reconnect()
    await asyncio.sleep(0.01)

    assert roc._reconnect_task is None
    inner.connect.assert_not_called()


async def test_close_does_not_swallow_callers_cancellation():
    """G-52 (#221): si cancelan a quien llama a close() mientras espera a la reconexión,
    el cierre termina y la cancelación sale (antes `except CancelledError: pass`)."""
    inner = make_mock_client(GATEWAY_INFO)
    connecting = asyncio.Event()

    async def slow_connect():
        connecting.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)  # tarda en soltar: la cancelación del closer llega aquí
            raise

    inner.connect.side_effect = slow_connect
    roc = ReconnectingOpenClawClient(inner, "test")
    roc._ensure_loop()
    await connecting.wait()

    closer = asyncio.create_task(roc.close())
    await asyncio.sleep(0.01)
    closer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closer
    assert roc._reconnect_task.done()
    inner.close.assert_awaited_once()
