import asyncio
import logging
import time
from types import SimpleNamespace

import pytest

from fogar_gateway.core.exceptions import ClientInactive, ClientNotFound
from fogar_gateway.models.schemas import Client
from fogar_gateway.services.authz import Actor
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
    return Client(
        id=cid, key_hash=f"h-{cid}", is_active=True, user_id=user, home_id="home",
        scopes=frozenset({"tools:provide"}),
    )


def spec(
    name: str = "tv_netflix", *, confirm: bool = False, timeout_s: int = 20, level: str = "operate"
) -> ToolSpec:
    return ToolSpec(name, "d", SCHEMA, confirm, timeout_s, level)  # type: ignore[arg-type]


class Env:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, clock=time.monotonic) -> None:
        self.records: list[dict] = []
        self.audits: list[tuple] = []  # (actor, decision, campos)
        self.profiles: dict[tuple[str, str], str | None] = {}
        self.fresh: dict[str, Client] = {}  # key_hash → el aparato como está ahora en la BD
        self.turns: dict[str, SimpleNamespace] = {}  # sessionKey → turno abierto
        self.identity: tuple[str, frozenset[str]] | None = ("admin", frozenset({"home:admin"}))
        self.identity_reads: list[tuple] = []
        self.grants: dict[tuple, Actor] = {}  # (sessionKey, toolCallId) → who approved
        monkeypatch.setattr(store, "record_call", lambda **kw: self.records.append(kw))
        monkeypatch.setattr(store, "speaker_actions", lambda *a: None)  # un rol de serie
        monkeypatch.setattr(store, "speaker_rules", lambda *a: None)
        monkeypatch.setattr(store, "agent_may_use", lambda agent, tool: True)  # sin agente de Fogar
        monkeypatch.setattr(store, "actor_now", lambda who: who)  # nada ha cambiado desde que aprobó
        monkeypatch.setattr(
            store, "profile_for", lambda cid, uid: self.profiles.get((cid, uid))
        )

        def turn_identity(*args):
            self.identity_reads.append(args)
            return self.identity

        monkeypatch.setattr(store, "turn_identity", turn_identity)

        async def revalidate(key_hash):
            if key_hash not in self.fresh:
                raise ClientNotFound()
            return self.fresh[key_hash], None

        async def audit(actor, decision, **fields):
            self.audits.append((actor, decision, fields))

        monkeypatch.setattr(calls_mod.db_client, "revalidate", revalidate)
        monkeypatch.setattr(calls_mod, "audit", audit)
        self.clock = clock
        self.catalog = ToolCatalog()
        self.hub = FakeHub()
        self.index = FakeIndex([
            Conversation("house", "panel", "main", HOUSE_SK, "panel", None, "home", None),
            Conversation("mine", "phone", "main", MINE_SK, "panel", None, "home", "u1"),
        ])
        self.calls = ToolCalls(
            self.catalog, self.hub, self.index, clock=clock, turn_of=self.turns.get,
            take_grant=self._take_grant,
        )

    async def _take_grant(self, sk, tc, tool):
        return self.grants.pop((sk, tc, tool), self.grants.pop((sk, tc), None))

    def provide(self, c: Client, *tools: ToolSpec) -> FakeDevice:
        # una familia del hogar (`tv`) no la ofrece un aparato personal: el suyo es otra
        family = "tv" if c.user_id is None else "notes"
        self.catalog.note_owner("tv", c.id)  # lo que guarda la ruta (`claim_family`): el primero
        self.catalog.put(c, DeviceCatalog(family, tools or (spec(),), ()), self.clock())
        self.fresh[c.key_hash] = c
        dev = self.hub.devices.setdefault(c.id, FakeDevice())
        return dev

    def turn(
        self, session_key: str, by: str | None = "phone", ended: bool = False,
        run_id: str | None = None,
    ) -> None:
        self.turns[session_key] = SimpleNamespace(
            id="turn-1", ended=ended, by_client_id=by, run_id=run_id, joined=set(),
            speaker_role=None, by_name=None,
        )


def call(
    tool: str = "tv_netflix", args: dict | None = None, sk: str | None = HOUSE_SK,
    tool_call_id: str | None = "tc-1",
):
    return PluginCall(
        call_id="plugin-1",
        tool=tool,
        args={"action": "play"} if args is None else args,
        session_key=sk,
        agent_id="main",
        run_id="r1",
        tool_call_id=tool_call_id,
    )


ADMIN_APPROVER = Actor("person", "admin", "home", "u-admin", "admin-mac", frozenset({"home:admin"}), "http", "req-1")
MEMBER_APPROVER = Actor("person", "member", "home", "u-m", "m-phone", frozenset(), "http", "req-2")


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
    assert ev["audience"] == {"kind": "household", "role": "member"}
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


async def test_a_tool_disabled_by_an_admin_is_not_allowed(monkeypatch):
    env = Env(monkeypatch)
    c = client()
    dev = env.provide(c)
    env.catalog.set_enabled(c.id, spec().name, False)
    res = await env.calls.handle(call())
    assert res.error == "not_allowed"
    assert dev.published == []
    env.catalog.set_enabled(c.id, spec().name, True)  # reactivada, vuelve a servirse
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    env.calls.resolve(c.id, ev["call_id"], {"ok": True, "result": 1})
    assert (await task).ok


async def test_a_tool_disabled_during_the_call_never_reaches_the_device(monkeypatch):
    env = Env(monkeypatch)
    c = client()
    dev = env.provide(c)

    async def profile_while_an_admin_disables_it(cid, uid):
        env.catalog.set_enabled(c.id, spec().name, False)  # entre la decisión y la publicación
        return None

    monkeypatch.setattr(env.calls, "_profile", profile_while_an_admin_disables_it)
    res = await env.calls.handle(call(sk=MINE_SK))
    assert res.error == "not_allowed" and dev.published == []
    assert env.records[0]["outcome"] == "not_allowed"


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
    assert ev["audience"] == {
        "kind": "person", "user_id": "u1", "profile": "netflix:sito", "role": "member"
    }
    assert ev["conversation"] == "mine"
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    await task
    assert env.records[0]["user_id"] == "u1"


async def test_deleted_person_profile_null(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    task = asyncio.create_task(env.calls.handle(call(sk=MINE_SK)))
    ev = await until_published(dev)
    assert ev["audience"] == {"kind": "person", "user_id": "u1", "profile": None, "role": "member"}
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
    # La que se cancela, primero y sola: si salen a la vez, el orden de llegada no está garantizado.
    tasks = [asyncio.create_task(env.calls.handle(call()))]
    await until_published(dev)
    tasks += [asyncio.create_task(env.calls.handle(call())) for _ in range(7)]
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


async def test_other_devices_cannot_take_the_family_in_grace(monkeypatch):
    # antes un aparato que declaraba `tv` en la gracia se llevaba la llamada: ya no
    env = Env(monkeypatch)
    old = env.provide(client("tv1"))
    env.catalog.disconnected("tv1", time.monotonic())
    task = asyncio.create_task(env.calls.handle(call()))
    await asyncio.sleep(0.02)
    intruder = env.provide(client("tv2"))  # `put` lo rechaza: la familia sigue siendo de tv1
    phone = env.provide(client("phone", user="u1"))  # y uno personal no ofrece `tv`
    env.calls.catalog_changed()
    await asyncio.sleep(0.05)
    assert not task.done() and intruder.published == [] and phone.published == []
    env.provide(client("tv1"))  # vuelve el dueño
    env.calls.catalog_changed()
    ev = await until_published(old)
    assert env.calls.resolve("tv2", ev["call_id"], {"ok": True}) is False
    assert env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": 2})
    assert (await task).result == 2
    assert env.records[0]["provider_client_id"] == "tv1"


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


# --- nivel, techo del agente y actor del turno (ADR 2026-12-04 §2.2, §2.4, §2.6) ----------


@pytest.mark.parametrize("level", ["sensitive", "manage"])
@pytest.mark.parametrize("conv", ["house", "mine", "no-turn"])
async def test_sensitive_and_manage_never_reach_the_device(monkeypatch, level, conv):
    """Ni un member/desconocido ni un owner en su privado: el agente tiene techo `operate`."""
    env = Env(monkeypatch)
    dev = env.provide(client(), spec(level=level))
    env.identity = ("owner", frozenset({"home:admin"}))
    sk = MINE_SK if conv == "mine" else HOUSE_SK
    if conv != "no-turn":
        env.turn(sk)
    res = await env.calls.handle(call(sk=sk))
    # Without an approval behind it: `not_approved` for a sensitive one, `not_allowed` for manage.
    error = "not_approved" if level == "sensitive" else "not_allowed"
    assert res.to_plugin() == {"ok": False, "error": error}
    assert dev.published == []
    (_, decision, fields), = env.audits
    assert (decision.effect, decision.reason) == ("deny", "agent_ceiling")
    assert decision.action == f"tools.call.{level}"
    assert fields["outcome"] == error


async def test_an_approved_sensitive_call_runs_once_as_the_approver_with_the_conversations_audience(
    monkeypatch,
):
    env = Env(monkeypatch)
    dev = env.provide(client(), spec(level="sensitive"))
    env.grants[(HOUSE_SK, "tc-1")] = ADMIN_APPROVER
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    assert ev["audience"] == {"kind": "household", "role": "member"}  # not the admin's
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    assert (await task).ok
    actor, decision, fields = env.audits[0]
    assert actor is ADMIN_APPROVER
    # A sensitive act is `confirm`; the approval was that confirmation (audited as such).
    assert (decision.effect, decision.action) == ("confirm", "tools.call.sensitive")
    assert fields["outcome"] == "ok"
    # One use: the same call again (or a replay) has nothing behind it.
    again = await env.calls.handle(call())
    assert again.to_plugin() == {"ok": False, "error": "not_approved"}


async def test_a_grant_for_another_tool_call_does_not_count(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client(), spec(level="sensitive"))
    env.grants[(HOUSE_SK, "tc-other")] = ADMIN_APPROVER
    env.grants[(MINE_SK, "tc-1")] = ADMIN_APPROVER
    res = await env.calls.handle(call())
    assert res.to_plugin() == {"ok": False, "error": "not_approved"}
    assert dev.published == []


async def test_an_approver_without_the_level_is_still_refused(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client(), spec(level="sensitive"))
    env.grants[(HOUSE_SK, "tc-1")] = MEMBER_APPROVER
    res = await env.calls.handle(call())
    assert res.to_plugin() == {"ok": False, "error": "not_allowed"}
    assert dev.published == []
    assert env.audits[0][0] is MEMBER_APPROVER


def _boom(who):
    raise RuntimeError("BD")


@pytest.mark.parametrize(("now", "error"), [
    (lambda who: MEMBER_APPROVER, "not_allowed"),  # le bajaron el rol tras aprobar
    (lambda who: None, "not_approved"),  # ya no entra
    (_boom, "not_approved"),  # no se sabe: no se hace
])
async def test_the_approver_is_read_again_when_the_call_runs(monkeypatch, now, error):
    env = Env(monkeypatch)
    dev = env.provide(client(), spec(level="sensitive"))
    env.grants[(HOUSE_SK, "tc-1")] = ADMIN_APPROVER
    monkeypatch.setattr(store, "actor_now", now)
    res = await env.calls.handle(call())
    assert res.to_plugin() == {"ok": False, "error": error} and dev.published == []


async def test_an_approval_does_not_cover_a_tool_that_became_manage(monkeypatch):
    # Approved while sensitive; by the time it runs, the tool is manage: refused even for an admin.
    env = Env(monkeypatch)
    dev = env.provide(client(), spec(level="sensitive"))
    env.grants[(HOUSE_SK, "tc-1")] = ADMIN_APPROVER
    real_decide = calls_mod.decide

    def as_manage(conv, provider, tool, actor):
        return real_decide(conv, provider, spec(level="manage"), actor)

    monkeypatch.setattr(calls_mod, "decide", as_manage)
    res = await env.calls.handle(call())
    assert res.to_plugin() == {"ok": False, "error": "not_allowed"}
    assert dev.published == []


@pytest.mark.parametrize("level", ["read", "operate", "manage"])
async def test_a_grant_is_only_taken_for_a_sensitive_tool(monkeypatch, level):
    env = Env(monkeypatch)
    dev = env.provide(client(), spec(level=level))
    env.grants[(HOUSE_SK, "tc-1")] = ADMIN_APPROVER
    task = asyncio.create_task(env.calls.handle(call()))
    if level == "manage":
        assert (await task).to_plugin() == {"ok": False, "error": "not_allowed"}
    else:
        ev = await until_published(dev)
        env.calls.resolve("tv1", ev["call_id"], {"ok": True})
        await task
    assert (HOUSE_SK, "tc-1") in env.grants  # untouched
    assert env.audits[0][0] is not ADMIN_APPROVER


@pytest.mark.parametrize("level", ["read", "operate"])
async def test_read_and_operate_are_served(monkeypatch, level):
    env = Env(monkeypatch)
    dev = env.provide(client(), spec(level=level))
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    assert (await task).ok
    assert env.audits[0][1].effect == "allow"


async def test_a_5_3_tv_without_level_still_serves_operate(monkeypatch):
    from fogar_gateway.services.tools.catalog import parse_catalog

    body = {"family": "tv", "tools": [
        {"name": "tv_netflix", "description": "d", "input_schema": SCHEMA}  # sin level
    ]}
    parsed = parse_catalog(body, {"tv": frozenset({"tv_netflix"})})
    env = Env(monkeypatch)
    dev = env.provide(client(), *parsed.tools)
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    assert (await task).ok


async def test_confirm_with_a_level_is_still_disabled(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client(), spec(confirm=True, level="read"))
    res = await env.calls.handle(call())
    assert res.error == "not_allowed" and dev.published == []


async def test_actor_without_a_turn_is_unknown(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    for sk in (HOUSE_SK, MINE_SK):  # también en la privada: una tarea programada no es su dueño
        task = asyncio.create_task(env.calls.handle(call(sk=sk)))
        await until_published(dev, len(env.audits) + 1)
        env.calls.resolve("tv1", dev.published[-1]["call_id"], {"ok": True})
        await task
    for actor, _, _ in env.audits:
        assert (actor.kind, actor.role, actor.channel) == ("unknown", "member", "agent")
        assert (actor.user_id, actor.agent_id, actor.run_id) == (None, "main", "r1")
    assert env.identity_reads == []  # y sin turno no se lee a nadie
    assert dev.published[-1]["audience"]["role"] == "member"


async def test_household_conversation_actor_is_unknown_even_if_an_admin_started_the_turn(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.turn(HOUSE_SK, by="phone")
    task = asyncio.create_task(env.calls.handle(call()))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    await task
    actor = env.audits[0][0]
    assert (actor.kind, actor.role, actor.user_id, actor.device_id) == ("unknown", "member", None, "phone")
    assert actor.trace_id == "turn-1"
    assert ev["audience"] == {"kind": "household", "role": "member"}
    assert env.identity_reads == []


async def test_private_conversation_actor_is_the_owner_with_the_role_of_now(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.turn(MINE_SK, by="phone")
    env.identity = ("admin", frozenset({"home:admin", "conversations:write"}))
    task = asyncio.create_task(env.calls.handle(call(sk=MINE_SK)))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    await task
    actor = env.audits[0][0]
    assert (actor.kind, actor.role, actor.user_id, actor.device_id) == ("person", "admin", "u1", "phone")
    assert (actor.home_id, actor.trace_id) == ("home", "turn-1")
    assert env.identity_reads == [("home", "u1", "phone")]
    assert ev["audience"]["role"] == "admin"
    # le bajan el rol: la siguiente llamada ya lo ve (se lee en cada llamada, no se cachea)
    env.identity = ("member", frozenset({"conversations:write"}))
    task = asyncio.create_task(env.calls.handle(call(sk=MINE_SK)))
    ev = await until_published(dev, 2)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    await task
    assert env.audits[1][0].role == "member" and ev["audience"]["role"] == "member"


async def test_audience_role_is_capped_by_the_origin_device(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.turn(MINE_SK)
    env.identity = ("owner", frozenset({"conversations:write"}))  # el aparato de origen sin home:admin
    task = asyncio.create_task(env.calls.handle(call(sk=MINE_SK)))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    await task
    assert env.audits[0][0].role == "owner" and ev["audience"]["role"] == "member"


@pytest.mark.parametrize("identity", [None, "boom"])
async def test_owner_gone_or_unreadable_degrades_to_unknown(monkeypatch, identity):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.turn(MINE_SK)
    if identity is None:
        env.identity = None
    else:
        def boom(*a):
            raise RuntimeError("db")

        monkeypatch.setattr(store, "turn_identity", boom)
    task = asyncio.create_task(env.calls.handle(call(sk=MINE_SK)))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    await task
    assert env.audits[0][0].kind == "unknown" and ev["audience"]["role"] == "member"


async def test_an_ended_turn_is_no_turn(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.turn(MINE_SK, ended=True)
    task = asyncio.create_task(env.calls.handle(call(sk=MINE_SK)))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    await task
    assert env.audits[0][0].kind == "unknown" and env.audits[0][0].trace_id == "plugin-1"


@pytest.mark.parametrize("turn_run, same", [("r1", True), (None, True), ("otro", False)])
async def test_a_call_of_another_run_is_not_the_owners_turn(monkeypatch, turn_run, same):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.turn(MINE_SK, run_id=turn_run)  # la llamada trae run_id="r1"
    task = asyncio.create_task(env.calls.handle(call(sk=MINE_SK)))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True})
    await task
    actor = env.audits[0][0]
    if same:  # mismo run, o el turno aún no conoce el suyo: es del dueño
        assert (actor.kind, actor.user_id) == ("person", "u1")
    else:  # otro run: ni identidad, ni rol, ni aparato de origen, ni el id del turno
        assert (actor.kind, actor.role, actor.user_id, actor.device_id) == ("unknown", "member", None, None)
        assert actor.trace_id == "plugin-1" and env.identity_reads == []
        assert ev["audience"]["role"] == "member"


async def test_a_session_key_without_a_conversation_is_denied_and_audited(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    res = await env.calls.handle(call(sk="agent:main:cron-x"))
    assert res.error == "not_allowed" and dev.published == []
    (actor, decision, fields), = env.audits
    assert (decision.effect, decision.reason) == ("deny", "not_visible")
    assert fields["conversation_id"] is None and actor.kind == "unknown"


# --- el proveedor, revalidado en la llamada ------------------------------------------------


async def test_a_provider_that_lost_tools_provide_gets_nothing(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.fresh["h-tv1"] = client().model_copy(update={"scopes": frozenset({"conversations:read"})})
    res = await env.calls.handle(call())
    assert res.error == "not_allowed" and dev.published == []
    assert env.audits[0][1].reason == "missing_scope"


@pytest.mark.parametrize("gone", [ClientNotFound(), ClientInactive(), RuntimeError("db")])
async def test_a_retired_or_inactive_provider_gets_nothing(monkeypatch, gone):
    env = Env(monkeypatch)
    dev = env.provide(client())

    async def revalidate(key_hash):
        raise gone

    monkeypatch.setattr(calls_mod.db_client, "revalidate", revalidate)
    res = await env.calls.handle(call())
    assert res.error == "not_allowed" and dev.published == []


async def test_a_provider_that_changed_home_is_rechecked(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.fresh["h-tv1"] = client().model_copy(update={"home_id": "other-home"})
    res = await env.calls.handle(call())
    assert res.error == "not_allowed" and dev.published == []


async def test_a_provider_that_is_another_device_now_is_refused(monkeypatch):
    env = Env(monkeypatch)
    env.provide(client())
    env.fresh["h-tv1"] = client("tv9")  # el hash ya es de otro aparato
    assert (await env.calls.handle(call())).error == "not_allowed"


# --- auditoría --------------------------------------------------------------------------------


async def test_every_call_leaves_an_audit_row_with_ids_only(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client())
    env.turn(MINE_SK)
    task = asyncio.create_task(env.calls.handle(call(args={"action": "argumento-secreto"}, sk=MINE_SK)))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": "resultado-secreto"})
    await task
    (actor, decision, fields), = env.audits
    assert actor.channel == "agent" and (actor.agent_id, actor.run_id) == ("main", "r1")
    assert (decision.effect, decision.action, decision.level) == ("allow", "tools.call.operate", "operate")
    assert fields == {
        "resource_type": "tool", "resource_id": "tv_netflix", "target": "tv_netflix",
        "outcome": "ok", "duration_ms": fields["duration_ms"], "conversation_id": "mine",
        "provider_device_id": "tv1", "call_id": "plugin-1",
    }
    assert isinstance(fields["duration_ms"], int)
    assert "secreto" not in repr(env.audits)
    assert len(env.records) == 1  # `tool_calls` se sigue escribiendo igual


@pytest.mark.parametrize(
    "tool, call_id",
    [
        ("tv_x\nFAKE LOG LINE", "ok-id_1"),
        ("a" * 65, "ok-id_1"),
        ("tv_netflix", "id con espacios"),
        ("tv_netflix", "x" * 129),
        ("tv_netflix", "\x1b[31mrojo"),
    ],
)
async def test_a_tool_or_call_id_that_does_not_fit_is_logged_and_audited_as_a_question_mark(
    monkeypatch, caplog, tool, call_id
):
    env = Env(monkeypatch)
    env.provide(client())
    plugin_call = PluginCall(call_id, tool, {}, HOUSE_SK, "main", "r1")
    with caplog.at_level("DEBUG", logger="fogar_gateway.services.tools.calls"):
        await env.calls.handle(plugin_call)
    (_, _, fields), = env.audits
    (rec,) = env.records
    bad = [tool, call_id]
    shown = "|".join([rec["tool"], fields["target"], fields["resource_id"], fields["call_id"], caplog.text])
    assert not any(b in shown for b in bad if b not in ("tv_netflix", "ok-id_1"))
    assert fields["call_id"] == ("?" if call_id != "ok-id_1" else "ok-id_1")
    assert fields["target"] == fields["resource_id"] == rec["tool"] == ("?" if tool != "tv_netflix" else "tv_netflix")


async def test_a_valid_tool_and_call_id_are_kept_as_they_are(monkeypatch):
    env = Env(monkeypatch)
    env.provide(client())
    await env.calls.handle(PluginCall("call_01-AZ", "tv_nav", {}, HOUSE_SK, "main", "r1"))
    (_, _, fields), = env.audits
    assert (fields["call_id"], fields["target"]) == ("call_01-AZ", "tv_nav")


async def test_failures_are_audited_with_their_outcome(monkeypatch):
    env = Env(monkeypatch)
    assert (await env.calls.handle(call())).error == "device_offline"  # nadie ofrece la herramienta
    dev = env.provide(client())
    assert (await env.calls.handle(call(args=[]))).error == "invalid_args"
    assert [f["outcome"] for _, _, f in env.audits] == ["device_offline", "invalid_args"]
    assert env.audits[0][1].effect == "deny"  # sin herramienta no hay nivel: se apunta como el más alto
    assert env.audits[1][1].effect == "allow"  # permitida; falló después
    assert dev.published == []


async def test_a_failing_audit_does_not_change_the_call(monkeypatch):
    # `audit` real: sin BD levanta dentro del hilo y se traga (cuenta y log por tipo)
    from fogar_gateway.services import audit as audit_mod

    env = Env(monkeypatch)
    monkeypatch.undo()  # deshace los parches de Env
    monkeypatch.setattr(store, "record_call", lambda **kw: env.records.append(kw))
    monkeypatch.setattr(store, "agent_may_use", lambda agent, tool: True)

    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(audit_mod, "record_audit", boom)
    before = audit_mod.counters["failed"]
    res = await env.calls.handle(call())
    assert res.error == "device_offline" and len(env.records) == 1
    assert audit_mod.counters["failed"] == before + 1


@pytest.mark.parametrize("sk", [HOUSE_SK, MINE_SK])
async def test_a_role_without_the_house_does_not_reach_it_through_the_agent(monkeypatch, sk):
    """El rol propio de quien habla manda también en una conversación del hogar; si no se puede leer,
    no puede nada."""
    from fogar_gateway.services.authz.permissions import actions_of

    env = Env(monkeypatch)
    env.provide(client("tele"), spec())
    def unreadable(*a):
        raise RuntimeError

    for actions in (lambda *a: actions_of({"chat"}), lambda *a: actions_of({"chat", "house.view"}), unreadable):
        monkeypatch.setattr(store, "speaker_actions", actions)
        assert (await env.calls.handle(call(sk=sk))).error == "not_allowed"
        actor, decision, _ = env.audits[-1]
        assert decision.effect == "deny" and actor.actions is not None
