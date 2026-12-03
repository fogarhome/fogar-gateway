import asyncio

import pytest

from fogar_gateway.core.config import settings
from fogar_gateway.services.ha.client import HaClient, HaError
from fogar_gateway.services.stats import gateway_stats


class Wire:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.fail = False

    async def __call__(self, msg: dict) -> None:
        if self.fail:
            raise ConnectionError("x")
        self.sent.append(msg)


async def _tick() -> None:
    await asyncio.sleep(0)
    await asyncio.sleep(0)


async def test_request_assigns_increasing_ids():
    wire = Wire()
    c = HaClient(wire)
    t1 = asyncio.create_task(c.request({"type": "a"}))
    await _tick()
    c.handle({"id": 1, "type": "result", "success": True, "result": None})
    await t1
    t2 = asyncio.create_task(c.request({"type": "b"}))
    await _tick()
    c.handle({"id": 2, "type": "result", "success": True, "result": None})
    await t2
    assert wire.sent == [
        {"type": "ha_ws", "payload": {"type": "a", "id": 1}},
        {"type": "ha_ws", "payload": {"type": "b", "id": 2}},
    ]


async def test_request_returns_result():
    wire = Wire()
    c = HaClient(wire)
    t = asyncio.create_task(c.request({"type": "a"}))
    await _tick()
    assert c.handle({"id": 1, "type": "result", "success": True, "result": [1, 2]})
    assert await t == [1, 2]


async def test_error_result_raises_code_only():
    c = HaClient(Wire())
    t = asyncio.create_task(c.request({"type": "a"}))
    await _tick()
    c.handle(
        {
            "id": 1,
            "type": "result",
            "success": False,
            "error": {"code": "unauthorized", "message": "secreto"},
        }
    )
    with pytest.raises(HaError) as ei:
        await t
    assert ei.value.code == "unauthorized"
    assert str(ei.value) == "unauthorized"
    assert "secreto" not in repr(ei.value)


async def test_request_timeout(monkeypatch):
    monkeypatch.setattr(settings, "HA_WS_REQUEST_TIMEOUT_S", 0.05)
    before = gateway_stats.snapshot()["home_assistant"]["request_timeouts"]
    c = HaClient(Wire())
    with pytest.raises(HaError) as ei:
        await c.request({"type": "a"})
    assert ei.value.code == "timeout"
    assert gateway_stats.snapshot()["home_assistant"]["request_timeouts"] == before + 1
    assert c.handle({"id": 1, "type": "result", "success": True}) is False


async def test_send_that_never_returns_times_out(monkeypatch):
    monkeypatch.setattr(settings, "HA_WS_REQUEST_TIMEOUT_S", 0.05)

    async def stuck(_msg: dict) -> None:
        await asyncio.Event().wait()

    c = HaClient(stuck)
    with pytest.raises(HaError) as ei:
        await asyncio.wait_for(c.request({"type": "a"}), 1.0)
    assert ei.value.code == "timeout"
    assert c.handle({"id": 1, "type": "result", "success": True}) is False  # nada pendiente


async def test_subscribe_routes_events():
    wire = Wire()
    c = HaClient(wire)
    got: list[dict] = []
    t = asyncio.create_task(c.subscribe("state_changed", got.append))
    await _tick()
    assert wire.sent[0]["payload"] == {
        "type": "subscribe_events",
        "event_type": "state_changed",
        "id": 1,
    }
    c.handle({"id": 1, "type": "result", "success": True, "result": None})
    assert await t == 1
    assert c.handle({"id": 1, "type": "event", "event": {"a": 1}}) is True
    assert got == [{"a": 1}]


async def test_unknown_id_returns_false():
    c = HaClient(Wire())
    assert c.handle({"id": 99, "type": "result", "success": True}) is False
    assert c.handle({"type": "result", "success": True}) is False
    assert c.handle({"id": 99, "type": "event", "event": {}}) is False


async def test_fail_all_fails_pending():
    c = HaClient(Wire())
    t = asyncio.create_task(c.request({"type": "a"}))
    await _tick()
    c.fail_all("unavailable")
    with pytest.raises(HaError) as ei:
        await t
    assert ei.value.code == "unavailable"


async def _subscribe(c: HaClient, got: list) -> int:
    t = asyncio.create_task(c.subscribe("state_changed", got.append))
    await _tick()
    c.handle({"id": 1, "type": "result", "success": True, "result": None})
    return await t


async def test_reset_unsubscribes_and_keeps_counting():
    wire = Wire()
    c = HaClient(wire)
    got: list = []
    sid = await _subscribe(c, got)
    await c.reset()
    assert wire.sent[-1]["payload"]["type"] == "unsubscribe_events"
    assert wire.sent[-1]["payload"]["subscription"] == sid
    assert c.handle({"id": sid, "type": "event", "event": {}}) is False
    t = asyncio.create_task(c.request({"type": "a"}))
    await _tick()
    assert wire.sent[-1]["payload"]["id"] > sid
    c.handle({"id": wire.sent[-1]["payload"]["id"], "type": "result", "success": True})
    await t


async def test_reset_send_that_never_returns_times_out_and_continues(monkeypatch):
    monkeypatch.setattr(settings, "HA_WS_REQUEST_TIMEOUT_S", 0.05)
    wire = Wire()
    c = HaClient(wire)
    got: list = []
    first = await _subscribe(c, got)
    t = asyncio.create_task(c.subscribe("state_changed", got.append))
    await _tick()
    c.handle({"id": 2, "type": "result", "success": True, "result": None})
    second = await t
    hang = [True]

    async def send(msg: dict) -> None:
        if hang.pop() if hang else False:  # la primera baja no vuelve
            await asyncio.Event().wait()
        wire.sent.append(msg)

    c._send = send
    await asyncio.wait_for(c.reset(), 1.0)  # sin plazo propio, esto colgaría
    unsubscribed = [m["payload"]["subscription"] for m in wire.sent if m["payload"]["type"] == "unsubscribe_events"]
    assert unsubscribed == [second] and first != second


async def test_reset_ignores_send_failure():
    wire = Wire()
    c = HaClient(wire)
    await _subscribe(c, [])
    wire.fail = True
    await c.reset()


async def test_close_then_request_fails():
    c = HaClient(Wire())
    c.close()
    assert c.closed
    with pytest.raises(HaError) as ei:
        await c.request({"type": "a"})
    assert ei.value.code == "closed"


async def test_cancelled_request_cleans_pending():
    c = HaClient(Wire())
    t = asyncio.create_task(c.request({"type": "a"}))
    await _tick()
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert c.handle({"id": 1, "type": "result", "success": True}) is False


async def test_send_failure_becomes_closed():
    wire = Wire()
    wire.fail = True
    c = HaClient(wire)
    with pytest.raises(HaError) as ei:
        await c.request({"type": "a"})
    assert ei.value.code == "closed"
    assert c.handle({"id": 1, "type": "result", "success": True}) is False
    with pytest.raises(HaError) as ei:
        await c.subscribe("state_changed", lambda _e: None)
    assert ei.value.code == "closed"
    assert c.handle({"id": 2, "type": "event", "event": {}}) is False


async def test_send_cancelled_propagates():
    async def send(_msg: dict) -> None:
        raise asyncio.CancelledError

    c = HaClient(send)
    with pytest.raises(asyncio.CancelledError):
        await c.request({"type": "a"})


@pytest.mark.parametrize(
    "code, expected",
    [
        ("not_found", "not_found"),
        ("Not Found", "error"),
        ("x" * 65, "error"),
        ("a\nb", "error"),
        (123, "error"),
        ("", "error"),
    ],
)
async def test_error_code_sanitized(code, expected):
    c = HaClient(Wire())
    t = asyncio.create_task(c.request({"type": "a"}))
    await _tick()
    c.handle({"id": 1, "type": "result", "success": False, "error": {"code": code}})
    with pytest.raises(HaError) as ei:
        await t
    assert ei.value.code == expected


async def test_subscribe_error_leaves_no_handler():
    c = HaClient(Wire())
    got: list = []
    t = asyncio.create_task(c.subscribe("state_changed", got.append))
    await _tick()
    c.handle({"id": 1, "type": "result", "success": False, "error": {"code": "unauthorized"}})
    with pytest.raises(HaError) as ei:
        await t
    assert ei.value.code == "unauthorized"
    assert c.handle({"id": 1, "type": "event", "event": {"a": 1}}) is False
    assert got == []


async def test_fail_all_then_send_failure_no_unretrieved_noise():
    import gc

    loop = asyncio.get_running_loop()
    seen: list[dict] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: seen.append(ctx))
    try:
        holder: list[HaClient] = []

        async def send(_msg: dict) -> None:
            holder[0].fail_all("closed")
            raise ConnectionError("x")

        holder.append(HaClient(send))
        with pytest.raises(HaError):
            await holder[0].request({"type": "a"})
        holder.clear()
        gc.collect()
        await _tick()
    finally:
        loop.set_exception_handler(previous)
    assert not [ctx for ctx in seen if "never retrieved" in str(ctx.get("message", ""))]


async def test_reset_unsubscribe_results_consumed_silently():
    wire = Wire()
    c = HaClient(wire)
    sid = await _subscribe(c, [])
    await c.reset()
    unsub = wire.sent[-1]["payload"]
    assert unsub["subscription"] == sid
    # La respuesta al `unsubscribe_events` no es un id desconocido...
    assert c.handle({"id": unsub["id"], "type": "result", "success": True}) is True
    # ...y solo se consume una vez.
    assert c.handle({"id": unsub["id"], "type": "result", "success": True}) is False


async def test_timed_out_subscribe_is_unsubscribed_on_reset(monkeypatch):
    monkeypatch.setattr(settings, "HA_WS_REQUEST_TIMEOUT_S", 0.02)
    wire = Wire()
    c = HaClient(wire)
    got: list = []
    with pytest.raises(HaError):
        await c.subscribe("state_changed", got.append)
    # HA pudo suscribirse igualmente: su resultado tardío y sus eventos se consumen sin
    # llamar al handler ni contar como desconocidos.
    assert c.handle({"id": 1, "type": "result", "success": True}) is True
    assert c.handle({"id": 1, "type": "event", "event": {"a": 1}}) is True
    assert got == []
    await c.reset()
    assert wire.sent[-1]["payload"]["type"] == "unsubscribe_events"
    assert wire.sent[-1]["payload"]["subscription"] == 1
    assert c.handle({"id": 1, "type": "event", "event": {"a": 1}}) is False


async def test_cancelled_subscribe_is_unsubscribed_on_reset():
    wire = Wire()
    c = HaClient(wire)
    t = asyncio.create_task(c.subscribe("state_changed", lambda _e: None))
    await _tick()
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    await c.reset()
    assert [m["payload"]["type"] for m in wire.sent] == ["subscribe_events", "unsubscribe_events"]
    assert wire.sent[-1]["payload"]["subscription"] == 1


async def test_subscribe_not_sent_is_not_unsubscribed():
    wire = Wire()
    wire.fail = True
    c = HaClient(wire)
    with pytest.raises(HaError):
        await c.subscribe("state_changed", lambda _e: None)
    wire.fail = False
    await c.reset()
    assert wire.sent == []


async def test_fail_pending_keeps_subscriptions():
    wire = Wire()
    c = HaClient(wire)
    got: list = []
    sid = await _subscribe(c, got)
    t = asyncio.create_task(c.request({"type": "a"}))
    await _tick()
    c.fail_pending("interrupted")
    with pytest.raises(HaError) as ei:
        await t
    assert ei.value.code == "interrupted"
    assert c.handle({"id": sid, "type": "event", "event": {"a": 1}}) is True
    assert got == [{"a": 1}]
