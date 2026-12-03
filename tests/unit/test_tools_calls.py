import asyncio
import logging
import time

import pytest

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.stats import gateway_stats
from fogar_gateway.services.tools import calls as calls_mod
from fogar_gateway.services.tools import store
from fogar_gateway.services.tools.calls import CallResult, PluginCall, ToolCalls
from fogar_gateway.services.tools.catalog import DeviceCatalog, ToolCatalog, ToolSpec

SCHEMA = {
    "type": "object",
    "properties": {"action": {"type": "string"}, "title": {"type": "string"}},
    "required": ["action"],
}
HOUSE_SK = "agent:main:fogar-house"
MINE_SK = "agent:main:fogar-mine"


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class FakeDevice:
    def __init__(self) -> None:
        self.published: list[dict] = []

    def publish_live(self, data: dict) -> None:
        self.published.append(data)


class FakeHub:
    def __init__(self) -> None:
        self.devices: dict[str, FakeDevice] = {}

    def device(self, client_id: str) -> FakeDevice | None:
        return self.devices.get(client_id)


class FakeIndex:
    def __init__(self, convs: list[Conversation]) -> None:
        self._by_key = {c.session_key: c for c in convs}

    def get(self, session_key: str) -> Conversation | None:
        return self._by_key.get(session_key)


def client(cid: str = "tv1", user: str | None = None) -> Client:
    return Client(id=cid, key_hash="h", is_active=True, user_id=user, home_id="home")


def spec(name: str = "tv_netflix", *, confirm: bool = False, timeout_s: int = 20) -> ToolSpec:
    return ToolSpec(name, "d", SCHEMA, confirm, timeout_s)


class Env:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, clock=time.monotonic) -> None:
        self.records: list[dict] = []
        self.profiles: dict[tuple[str, str], str | None] = {}
        monkeypatch.setattr(store, "record_call", lambda **kw: self.records.append(kw))
        monkeypatch.setattr(
            store, "profile_for", lambda cid, uid: self.profiles.get((cid, uid))
        )
        self.clock = clock
        self.catalog = ToolCatalog()
        self.hub = FakeHub()
        self.index = FakeIndex([
            Conversation("house", "panel", "main", HOUSE_SK, "panel", None, "home", None),
            Conversation("mine", "phone", "main", MINE_SK, "panel", None, "home", "u1"),
        ])
        self.calls = ToolCalls(self.catalog, self.hub, self.index, clock=clock)

    def provide(self, c: Client, *tools: ToolSpec) -> FakeDevice:
        self.catalog.put(c, DeviceCatalog("tv", tools or (spec(),), ()), self.clock())
        dev = self.hub.devices.setdefault(c.id, FakeDevice())
        return dev


def call(tool: str = "tv_netflix", args: dict | None = None, sk: str | None = HOUSE_SK):
    return PluginCall(
        call_id="plugin-1",
        tool=tool,
        args={"action": "play"} if args is None else args,
        session_key=sk,
        agent_id="main",
        run_id="r1",
    )


async def until_published(dev: FakeDevice, n: int = 1) -> dict:
    for _ in range(500):
        if len(dev.published) >= n:
            return dev.published[n - 1]
        await asyncio.sleep(0.005)
    raise AssertionError("no tool_call published")


@pytest.fixture(autouse=True)
def _stats():
    gateway_stats.reset()
    yield
    gateway_stats.reset()


async def test_happy_path_tv_netflix(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    before_ms = time.time() * 1000
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    assert ev["type"] == "tool_call"
    assert ev["tool"] == "tv_netflix"
    assert ev["args"] == {"action": "play"}
    assert ev["audience"] == {"kind": "household"}
    assert ev["conversation"] == "house"
    assert ev["call_id"] != "plugin-1" and len(ev["call_id"]) == 32
    assert isinstance(ev["deadline_ms"], int)
    assert before_ms + 19_000 < ev["deadline_ms"] < time.time() * 1000 + 21_000
    assert env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": {"playing": True}})
    res = await task
    assert res == CallResult(ok=True, result={"playing": True})
    assert res.to_plugin() == {"ok": True, "result": {"playing": True}}
    assert len(env.records) == 1
    r = env.records[0]
    assert r["outcome"] == "ok" and r["tool"] == "tv_netflix"
    assert r["conversation_id"] == "house" and r["user_id"] is None
    assert r["provider_client_id"] == "tv1"
    assert isinstance(r["ms"], int) and r["ms"] >= 0
    assert gateway_stats.snapshot()["tools"]["calls"] == {"ok": 1}


async def test_not_indexed_session_is_not_allowed(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    for sk in ("agent:main:cron-x", None):
        res = await env.calls.handle(call(sk=sk))
        assert res.to_plugin() == {"ok": False, "error": "not_allowed"}
    assert dev.published == []
    assert [r["outcome"] for r in env.records] == ["not_allowed", "not_allowed"]


async def test_private_device_from_household_conversation_not_allowed(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client("phone", user="u1"))
    res = await env.calls.handle(call(sk=HOUSE_SK))
    assert res.error == "not_allowed"
    assert dev.published == []
    # su dueño, en su conversación privada, sí
    task = asyncio.create_task(env.calls.handle(call(sk=MINE_SK)))
    ev = await until_published(dev)
    env.calls.resolve("phone", ev["call_id"], {"ok": True, "result": 1})
    assert (await task).ok


async def test_confirm_tool_not_allowed(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client(), spec(confirm=True))
    res = await env.calls.handle(call())
    assert res.error == "not_allowed"
    assert dev.published == []


@pytest.mark.parametrize("args", [{"title": "x"}, ["x"], "x"])  # también los no-objeto
async def test_invalid_args_never_reaches_device(monkeypatch, args):
    env = Env(monkeypatch)
    dev = env.provide(client())
    res = await env.calls.handle(call(args=args))
    assert res.to_plugin() == {"ok": False, "error": "invalid_args"}
    assert dev.published == []
    assert env.records[0]["outcome"] == "invalid_args"


async def test_device_offline_immediately(monkeypatch):
    env = Env(monkeypatch)
    res = await env.calls.handle(call())
    assert res.error == "device_offline"
    assert env.records[0]["outcome"] == "device_offline"
    assert env.records[0]["provider_client_id"] is None


async def test_grace_waits_3s_then_offline(monkeypatch):
    monkeypatch.setattr(calls_mod, "_GRACE_POLL_S", 0.01)
    clock = FakeClock()
    env = Env(monkeypatch, clock=clock)
    dev = env.provide(client())
    env.catalog.disconnected("tv1", clock())
    task = asyncio.create_task(env.calls.handle(call()))
    await asyncio.sleep(0.05)
    assert not task.done()  # en la gracia espera
    clock.t += 2.9
    await asyncio.sleep(0.05)
    assert not task.done()
    clock.t += 0.2  # 3.1 s
    res = await asyncio.wait_for(task, 1)
    assert res.error == "device_offline"
    assert dev.published == []
    assert env.records[0]["outcome"] == "device_offline"
    assert env.records[0]["provider_client_id"] == "tv1"


async def test_grace_reconnect_delivers(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.catalog.disconnected("tv1", time.monotonic())
    task = asyncio.create_task(env.calls.handle(call()))
    await asyncio.sleep(0.02)
    assert dev.published == []
    env.provide(client())
    env.calls.catalog_changed()
    ev = await until_published(dev)
    assert env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": None})
    res = await task
    assert res.ok and res.result is None


async def test_timeout_uses_tool_timeout_s(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client(), spec(timeout_s=1))
    t0 = time.monotonic()
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    assert ev["deadline_ms"] < time.time() * 1000 + 1500
    res = await task
    assert 0.9 < time.monotonic() - t0 < 2
    assert res.to_plugin() == {"ok": False, "error": "timeout"}
    assert env.records[0]["outcome"] == "timeout"
    # cerrada: una respuesta tardía no cuenta
    assert env.calls.resolve("tv1", ev["call_id"], {"ok": True}) is False


async def test_device_busy_after_8_in_flight(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    tasks = [asyncio.create_task(env.calls.handle(call())) for _ in range(8)]
    await until_published(dev, 8)
    res = await env.calls.handle(call())
    assert res.error == "device_busy"
    assert len(dev.published) == 8
    for ev in dev.published:
        env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    assert all(r.ok for r in await asyncio.gather(*tasks))
    # libre otra vez
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev, 9)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    assert (await task).ok


async def test_resolve_from_other_device_or_twice_returns_false(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    assert env.calls.resolve("intruso", ev["call_id"], {"ok": True}) is False
    assert env.calls.resolve("tv1", "no-existe", {"ok": True}) is False
    assert env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": 1}) is True
    assert env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": 2}) is False
    res = await task
    assert res.result == 1
    assert env.calls.resolve("tv1", ev["call_id"], {"ok": True}) is False
    assert len(env.records) == 1


async def test_result_too_large(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    assert env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": "x" * 70_000})
    res = await task
    assert res.to_plugin() == {"ok": False, "error": "device_error", "code": "result_too_large"}
    assert env.records[0]["outcome"] == "device_error"


async def test_result_at_limit_is_ok(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": "x" * (65536 - 2)})
    assert (await task).ok


async def test_bad_error_code_is_device_error_without_code(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    outs = []
    for err in ("personal_data", "Bad Code!", "x" * 65, 42, None):
        task = asyncio.create_task(env.calls.handle(call()))
        ev = await until_published(dev, len(outs) + 1)
        body = {"ok": False} if err is None else {"ok": False, "error": err}
        env.calls.resolve("tv1", ev["call_id"], body)
        outs.append((await task).to_plugin())
    assert outs[0] == {"ok": False, "error": "device_error", "code": "personal_data"}
    for o in outs[1:]:
        assert o == {"ok": False, "error": "device_error"}
    assert {r["outcome"] for r in env.records} == {"device_error"}


async def test_reconnect_mid_call_no_replay(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    env.catalog.disconnected("tv1", time.monotonic())
    env.calls.catalog_changed()
    await asyncio.sleep(0.02)
    env.provide(client())
    env.calls.catalog_changed()
    await asyncio.sleep(0.02)
    assert len(dev.published) == 1
    assert env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": "hecho"})
    assert (await task).result == "hecho"


async def test_fail_all_records_orchestrator_disconnected(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    tasks = [asyncio.create_task(env.calls.handle(call())) for _ in range(2)]
    await until_published(dev, 2)
    env.calls.fail_all("orchestrator_disconnected")
    results = [await t for t in tasks]
    assert all(r.error == "orchestrator_disconnected" for r in results)
    assert [r["outcome"] for r in env.records] == ["orchestrator_disconnected"] * 2
    assert env.calls.resolve("tv1", dev.published[0]["call_id"], {"ok": True}) is False
    assert gateway_stats.snapshot()["tools"]["calls"] == {"orchestrator_disconnected": 2}


async def test_profile_in_audience(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.profiles[("tv1", "u1")] = "netflix:sito"
    task = asyncio.create_task(env.calls.handle(call(sk=MINE_SK)))
    ev = await until_published(dev)
    assert ev["audience"] == {"kind": "person", "user_id": "u1", "profile": "netflix:sito"}
    assert ev["conversation"] == "mine"
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    await task
    assert env.records[0]["user_id"] == "u1"


async def test_deleted_person_profile_null(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    task = asyncio.create_task(env.calls.handle(call(sk=MINE_SK)))
    ev = await until_published(dev)
    assert ev["audience"] == {"kind": "person", "user_id": "u1", "profile": None}
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    await task


async def test_household_audience_never_looks_up_profile(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())

    def boom(*a):
        raise AssertionError("no lookup for household")

    monkeypatch.setattr(store, "profile_for", boom)
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    assert (await task).ok


async def test_external_cancel_cleans_up_and_reraises(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    tasks = [asyncio.create_task(env.calls.handle(call())) for _ in range(8)]
    await until_published(dev, 8)
    tasks[0].cancel()
    with pytest.raises(asyncio.CancelledError):
        await tasks[0]
    assert env.calls.resolve("tv1", dev.published[0]["call_id"], {"ok": True}) is False
    # su hueco quedó libre
    t9 = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev, 9)
    env.calls.fail_all("orchestrator_disconnected")
    for t in [*tasks[1:], t9]:
        await t
    assert ev["call_id"]


async def test_no_args_or_results_in_logs(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.profiles[("tv1", "u1")] = "netflix:perfil-secreto"
    task = asyncio.create_task(
        env.calls.handle(call(args={"action": "argumento-secreto"}, sk=MINE_SK))
    )
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": "resultado-secreto"})
    await task
    text = caplog.text
    assert "tools: llamada tool=tv_netflix provider=tv1 outcome=ok ms=" in text
    for secret in ("argumento-secreto", "resultado-secreto", "perfil-secreto"):
        assert secret not in text



async def test_same_device_back_in_grace_is_rechecked(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.catalog.disconnected("tv1", time.monotonic())
    task = asyncio.create_task(env.calls.handle(call()))
    await asyncio.sleep(0.02)
    env.provide(client(), spec(confirm=True))
    env.calls.catalog_changed()
    res = await asyncio.wait_for(task, 1)
    assert res.error == "not_allowed"
    assert dev.published == []
    assert env.records[0]["outcome"] == "not_allowed"


async def test_same_device_back_with_new_schema_rechecks_args(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.catalog.disconnected("tv1", time.monotonic())
    task = asyncio.create_task(env.calls.handle(call()))
    await asyncio.sleep(0.02)
    strict = ToolSpec("tv_netflix", "d", {**SCHEMA, "required": ["action", "title"]}, False, 20)
    env.provide(client(), strict)
    env.calls.catalog_changed()
    res = await asyncio.wait_for(task, 1)
    assert res.error == "invalid_args"
    assert dev.published == []


async def test_other_device_takes_over_in_grace(monkeypatch):
    env = Env(monkeypatch)
    old = env.provide(client("tv1"))
    env.catalog.disconnected("tv1", time.monotonic())
    task = asyncio.create_task(env.calls.handle(call()))
    await asyncio.sleep(0.02)
    new = env.provide(client("tv2"))
    env.calls.catalog_changed()
    ev = await until_published(new)
    assert old.published == []
    assert env.calls.resolve("tv1", ev["call_id"], {"ok": True}) is False
    assert env.calls.resolve("tv2", ev["call_id"], {"ok": True, "result": 2})
    assert (await task).result == 2
    assert env.records[0]["provider_client_id"] == "tv2"


async def test_other_private_device_takes_over_in_grace_not_allowed(monkeypatch):
    env = Env(monkeypatch)
    env.provide(client("tv1"))
    env.catalog.disconnected("tv1", time.monotonic())
    task = asyncio.create_task(env.calls.handle(call(sk=HOUSE_SK)))
    await asyncio.sleep(0.02)
    phone = env.provide(client("phone", user="u1"))
    env.calls.catalog_changed()
    res = await asyncio.wait_for(task, 1)
    assert res.error == "not_allowed"
    assert phone.published == []


async def test_fail_all_closes_call_waiting_in_grace(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.catalog.disconnected("tv1", time.monotonic())
    task = asyncio.create_task(env.calls.handle(call()))
    await asyncio.sleep(0.02)
    env.calls.fail_all("orchestrator_disconnected")
    env.provide(client())
    env.calls.catalog_changed()
    res = await asyncio.wait_for(task, 1)
    assert res.error == "orchestrator_disconnected"
    assert dev.published == []
    assert [r["outcome"] for r in env.records] == ["orchestrator_disconnected"]
    # las siguientes, normales
    t2 = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    assert (await t2).ok


async def test_fail_all_closes_call_in_profile_lookup(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    gate = asyncio.Event()
    loop = asyncio.get_running_loop()

    async def slow_profile(cid, uid):
        await gate.wait()
        return None

    monkeypatch.setattr(env.calls, "_profile", slow_profile)
    task = asyncio.create_task(env.calls.handle(call(sk=MINE_SK)))
    await asyncio.sleep(0.02)
    env.calls.fail_all("orchestrator_disconnected")
    loop.call_soon(gate.set)
    res = await asyncio.wait_for(task, 1)
    assert res.error == "orchestrator_disconnected"
    assert dev.published == []
    assert len(env.records) == 1
