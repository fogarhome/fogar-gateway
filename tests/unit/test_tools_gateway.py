"""Tools the gateway serves itself (a fake `ha_like` tool, no Home Assistant): the catalog, the
calls (`ToolCalls.handle`) and the per-call approval query (`ToolCalls.check`)."""

import asyncio
import logging
import time
from types import SimpleNamespace

import pytest

from fogar_gateway.models.schemas import Client
from fogar_gateway.services.authz import Actor
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.stats import gateway_stats
from fogar_gateway.services.tools import calls as calls_mod
from fogar_gateway.services.tools import store
from fogar_gateway.services.tools.calls import (
    CHECK_TIMEOUT_S,
    MAX_GATEWAY_IN_FLIGHT,
    CallResult,
    PluginCall,
    ToolCalls,
    ToolFailure,
)
from fogar_gateway.services.tools.catalog import (
    RESERVED_FAMILIES,
    CatalogInvalid,
    CheckResult,
    DeviceCatalog,
    GatewayCall,
    GatewayProvider,
    ToolCatalog,
    ToolSpec,
    parse_catalog,
)

SCHEMA = {
    "type": "object",
    "properties": {"entity_id": {"type": "string"}},
    "required": ["entity_id"],
    "additionalProperties": False,
}
HOUSE_SK = "agent:main:fogar-house"
APPROVER = Actor("person", "admin", "home", "u-admin", "admin-mac", frozenset({"home:admin"}), "http", "req-1")


def spec(name: str = "ha_like", level: str = "operate", timeout_s: int = 20) -> ToolSpec:
    return ToolSpec(name, "d", SCHEMA, False, timeout_s, level)  # type: ignore[arg-type]


def plugin_call(
    tool: str = "ha_like", args: object = None, sk: str | None = HOUSE_SK,
    tool_call_id: str | None = "tc-1",
) -> PluginCall:
    return PluginCall(
        "plugin-1", tool, {"entity_id": "light.x"} if args is None else args, sk, "main", "r1",
        tool_call_id,
    )


class Env:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.records: list[dict] = []
        self.audits: list[tuple] = []
        self.grants: dict[tuple, Actor] = {}
        self.grant_asks: list[tuple] = []
        self.seen: list[GatewayCall] = []
        monkeypatch.setattr(store, "record_call", lambda **kw: self.records.append(kw))
        monkeypatch.setattr(store, "profile_for", lambda cid, uid: None)
        monkeypatch.setattr(store, "speaker_actions", lambda *a: None)  # un rol de serie
        monkeypatch.setattr(store, "speaker_rules", lambda *a: None)
        monkeypatch.setattr(store, "agent_may_use", lambda agent, tool: True)  # sin agente de Fogar
        monkeypatch.setattr(store, "actor_now", lambda who: who)
        monkeypatch.setattr(store, "turn_identity", lambda *a: ("admin", frozenset({"home:admin"})))

        async def audit(actor, decision, **fields):
            self.audits.append((actor, decision, fields))

        monkeypatch.setattr(calls_mod, "audit", audit)
        self.catalog = ToolCatalog()
        self.devices: list[dict] = []
        hub = SimpleNamespace(device=lambda cid: SimpleNamespace(publish_live=self.devices.append))
        self.index = SimpleNamespace(
            get=lambda sk: Conversation(
                "house", "panel", "main", HOUSE_SK, "panel", None, "home", None
            ) if sk == HOUSE_SK else None
        )
        self.turns: dict[str, SimpleNamespace] = {}
        self.now = 1000.0
        self.calls = ToolCalls(
            self.catalog, hub, self.index, turn_of=self.turns.get, take_grant=self._take_grant,
            clock=lambda: self.now,
        )

    async def _take_grant(self, sk, tc, tool):
        self.grant_asks.append((sk, tc, tool))
        return self.grants.pop((sk, tc, tool), None)

    def register(self, result: object = None, *, level: str = "operate", **kw) -> None:
        async def handler(call: GatewayCall) -> object:
            self.seen.append(call)
            return {"done": True} if result is None else result

        self.catalog.register_gateway_tool("ha", spec(level=level), handler, **kw)


@pytest.fixture(autouse=True)
def _stats():
    gateway_stats.reset()
    yield
    gateway_stats.reset()


# --- the catalog ---------------------------------------------------------------------------


def test_provider_of_and_snapshot_give_a_gateway_provider_never_a_client():
    catalog = ToolCatalog()

    async def handler(call):
        return None

    catalog.register_gateway_tool("ha", spec(), handler)
    provider, tool, live = catalog.provider_of("ha_like", time.monotonic())  # type: ignore[misc]
    assert provider == GatewayProvider("ha") and not isinstance(provider, Client)
    assert provider.id == "gateway" and live and tool.name == "ha_like"
    assert catalog.snapshot(time.monotonic()) == [(GatewayProvider("ha"), tool, True)]


def test_spec_check_follows_the_check_handler():
    catalog = ToolCatalog()

    async def handler(call):
        return None

    async def check(call):
        return CheckResult("allow")

    catalog.register_gateway_tool("ha", spec("with"), handler, check=check)
    catalog.register_gateway_tool("ha", spec("without"), handler)
    assert catalog.gateway_tool("with").spec.check is True  # type: ignore[union-attr]
    assert catalog.gateway_tool("without").spec.check is False  # type: ignore[union-attr]


def test_unavailable_gateway_tool_is_not_offered_and_notifies_when_it_comes_back():
    catalog = ToolCatalog()
    ready = False
    changes: list[int] = []
    catalog.on_change = lambda: changes.append(1)

    async def handler(call):
        return None

    catalog.register_gateway_tool("ha", spec(), handler, available=lambda: ready)
    assert catalog.provider_of("ha_like", 0.0) is None and catalog.snapshot(0.0) == []
    ready = True
    catalog.notify_changed()
    assert catalog.provider_of("ha_like", 0.0) is not None and len(changes) == 2


def test_a_failing_availability_callback_means_unavailable_and_logs_only_its_type(caplog):
    catalog = ToolCatalog()

    def boom():
        raise RuntimeError("token=hunter2")

    async def handler(call):
        return None

    catalog.register_gateway_tool("ha", spec(), handler, available=boom)
    with caplog.at_level(logging.DEBUG):
        assert catalog.provider_of("ha_like", 0.0) is None
    assert "RuntimeError" in caplog.text and "hunter2" not in caplog.text


def test_duplicate_or_odd_names_are_refused():
    catalog = ToolCatalog()

    async def handler(call):
        return None

    catalog.register_gateway_tool("ha", spec(), handler)
    with pytest.raises(ValueError):
        catalog.register_gateway_tool("ha", spec(), handler)
    with pytest.raises(ValueError):
        catalog.register_gateway_tool("ha", spec("bad name!"), handler)


def test_a_gateway_tool_shadows_a_device_tool_of_the_same_name_even_when_unavailable():
    catalog = ToolCatalog()
    device = Client(id="d1", key_hash="h", is_active=True, user_id=None, home_id="home", scopes=frozenset())
    catalog.note_owner("tv", "d1")
    assert catalog.put(device, DeviceCatalog("tv", (spec("tv_power"),), ()), 0.0) == []

    async def handler(call):
        return None

    catalog.register_gateway_tool("ha", spec("tv_power"), handler, available=lambda: False)
    assert catalog.provider_of("tv_power", 0.0) is None
    assert catalog.snapshot(0.0) == []


# --- calls ------------------------------------------------------------------------------------


async def test_the_call_reaches_the_handler_not_a_device(monkeypatch):
    env = Env(monkeypatch)
    env.register()
    res = await env.calls.handle(plugin_call())
    assert res == CallResult(True, result={"done": True})
    assert env.devices == []
    (seen,) = env.seen
    assert seen.tool == "ha_like" and seen.args == {"entity_id": "light.x"}
    assert seen.conversation.id == "house" and seen.actor.kind == "unknown"
    assert seen.approver is None and seen.tool_call_id == "tc-1"
    (rec,) = env.records
    assert rec["provider_client_id"] == "gateway" and rec["outcome"] == "ok" and rec["tool"] == "ha_like"
    (_, _, fields) = env.audits[0]
    assert fields["provider_device_id"] == "gateway" and fields["outcome"] == "ok"
    assert gateway_stats.snapshot()["tools"]["calls"] == {"ok": 1}


async def test_the_agent_ceiling_still_applies(monkeypatch):
    env = Env(monkeypatch)
    env.register(level="manage")
    res = await env.calls.handle(plugin_call())
    assert res.error == "not_allowed" and env.seen == []
    assert env.records[0]["provider_client_id"] == "gateway"


async def test_unknown_session_and_unavailable_tool_never_reach_the_handler(monkeypatch):
    env = Env(monkeypatch)
    env.register(available=lambda: False)
    assert (await env.calls.handle(plugin_call())).error == "device_offline"
    env2 = Env(monkeypatch)
    env2.register()
    assert (await env2.calls.handle(plugin_call(sk="agent:main:cron"))).error == "not_allowed"
    assert env.seen == [] and env2.seen == []


async def test_invalid_args_do_not_reach_the_handler(monkeypatch):
    env = Env(monkeypatch)
    env.register()
    for args in ({"nope": 1}, {"entity_id": 3}, ["x"]):
        assert (await env.calls.handle(plugin_call(args=args))).error == "invalid_args"
    assert env.seen == []


async def test_handler_exception_is_a_generic_error_and_leaks_nothing(monkeypatch, caplog):
    env = Env(monkeypatch)

    async def handler(call):
        raise RuntimeError("token=hunter2")

    env.catalog.register_gateway_tool("ha", spec(), handler)
    with caplog.at_level(logging.DEBUG):
        res = await env.calls.handle(plugin_call())
    assert res.to_plugin() == {"ok": False, "error": "device_error"}
    assert "hunter2" not in caplog.text and "hunter2" not in str(env.records)
    assert env.records[0]["outcome"] == "device_error"
    # the in-flight slot is released
    assert env.calls._gateway_in_flight == 0


async def test_tool_failure_carries_a_stable_code(monkeypatch):
    env = Env(monkeypatch)
    codes = iter(["not_found", "not_approved", "Not Valid!"])

    async def handler(call):
        raise ToolFailure(next(codes))

    env.catalog.register_gateway_tool("ha", spec(), handler)
    assert (await env.calls.handle(plugin_call())).to_plugin() == {
        "ok": False, "error": "device_error", "code": "not_found",
    }
    assert (await env.calls.handle(plugin_call())).to_plugin() == {"ok": False, "error": "not_approved"}
    assert (await env.calls.handle(plugin_call())).to_plugin() == {"ok": False, "error": "device_error"}


async def test_result_too_large_and_unserialisable_results(monkeypatch):
    env = Env(monkeypatch)
    env.register("x" * (calls_mod.MAX_RESULT_BYTES + 1))
    res = await env.calls.handle(plugin_call())
    assert res == CallResult(False, error="device_error", code="result_too_large")
    env2 = Env(monkeypatch)
    env2.register(object())
    assert (await env2.calls.handle(plugin_call())).code == "result_too_large"


async def test_a_slow_handler_times_out(monkeypatch):
    env = Env(monkeypatch)

    async def handler(call):
        await asyncio.sleep(10)

    env.catalog.register_gateway_tool("ha", ToolSpec("ha_like", "d", SCHEMA, False, 1, "operate"), handler)
    assert (await env.calls.handle(plugin_call())).error == "timeout"
    assert env.calls._gateway_in_flight == 0


async def test_concurrency_is_bounded(monkeypatch):
    env = Env(monkeypatch)
    release = asyncio.Event()

    async def handler(call):
        await release.wait()
        return 1

    env.catalog.register_gateway_tool("ha", spec(), handler)
    tasks = [asyncio.create_task(env.calls.handle(plugin_call())) for _ in range(MAX_GATEWAY_IN_FLIGHT)]
    for _ in range(100):
        if env.calls._gateway_in_flight == MAX_GATEWAY_IN_FLIGHT:
            break
        await asyncio.sleep(0.01)
    assert (await env.calls.handle(plugin_call())).error == "device_busy"
    release.set()
    assert all(r.ok for r in await asyncio.gather(*tasks))
    assert env.calls._gateway_in_flight == 0


# --- grants and approver -----------------------------------------------------------------------


async def test_a_check_tool_gets_the_approver_when_a_grant_exists_and_none_otherwise(monkeypatch):
    env = Env(monkeypatch)
    decisions = iter(["allow", "approval", "allow"])

    async def check(call):
        return CheckResult(next(decisions), title="t")  # type: ignore[arg-type]

    env.register(check=check)
    await env.calls.check(plugin_call())
    assert (await env.calls.handle(plugin_call())).ok
    assert env.seen[-1].approver is None
    await env.calls.check(plugin_call())
    env.grants[(HOUSE_SK, "tc-1", "ha_like")] = APPROVER
    assert (await env.calls.handle(plugin_call())).ok
    assert env.seen[-1].approver == APPROVER
    # the speaker stays the turn's actor, and the grant is one use
    assert env.seen[-1].actor.kind == "unknown"
    await env.calls.check(plugin_call())
    assert (await env.calls.handle(plugin_call())).ok and env.seen[-1].approver is None
    assert env.grant_asks == [(HOUSE_SK, "tc-1", "ha_like")] * 3


async def test_a_tool_without_check_or_sensitive_level_never_asks_for_a_grant(monkeypatch):
    env = Env(monkeypatch)
    env.register()
    assert (await env.calls.handle(plugin_call())).ok
    assert env.grant_asks == []


def test_a_check_tool_must_be_read_or_operate():
    catalog = ToolCatalog()

    async def handler(call):
        return None

    async def check(call):
        return CheckResult("allow")

    for level in ("sensitive", "manage"):
        with pytest.raises(ValueError):
            catalog.register_gateway_tool("ha", spec(level=level), handler, check=check)
    catalog.register_gateway_tool("ha", spec("r", level="read"), handler, check=check)
    catalog.register_gateway_tool("ha", spec("o", level="operate"), handler, check=check)
    # without check any level is fine
    catalog.register_gateway_tool("ha", spec("s", level="sensitive"), handler)


async def test_a_sensitive_gateway_tool_without_check_works_like_a_device_one(monkeypatch):
    env = Env(monkeypatch)
    env.register(level="sensitive")
    assert (await env.calls.handle(plugin_call())).error == "not_approved"
    env.grants[(HOUSE_SK, "tc-1", "ha_like")] = APPROVER
    assert (await env.calls.handle(plugin_call())).ok
    assert env.seen[-1].approver == APPROVER


# --- check -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("decision", ["allow", "approval", "deny"])
async def test_check_relays_the_handler_decision(monkeypatch, decision):
    env = Env(monkeypatch)

    async def check(call):
        return CheckResult(decision, title="Open lock", description="Front door", reason="r")  # type: ignore[arg-type]

    env.register(check=check)
    res = await env.calls.check(plugin_call())
    # An approval also says where it was asked from (here, no turn: no device behind it).
    about = "Sin aparato detrás (una tarea o un aviso) · Front door" if decision == "approval" else "Front door"
    assert res.to_plugin() == {
        "decision": decision, "title": "Open lock", "description": about, "reason": "r",
    }
    assert env.seen == [] and env.records == []  # asking does not run or record anything


async def test_check_passes_the_turn_actor_and_validated_args(monkeypatch):
    env = Env(monkeypatch)
    got: list[GatewayCall] = []

    async def check(call):
        got.append(call)
        return CheckResult("allow")

    env.register(check=check)
    await env.calls.check(plugin_call())
    assert got[0].approver is None and got[0].actor.kind == "unknown"
    assert got[0].args == {"entity_id": "light.x"} and got[0].tool_call_id == "tc-1"


async def test_check_denies_what_is_unknown_unavailable_or_has_no_check(monkeypatch):
    env = Env(monkeypatch)
    assert (await env.calls.check(plugin_call("nope"))).decision == "deny"
    env.register()  # no check handler
    assert (await env.calls.check(plugin_call())).decision == "deny"
    env2 = Env(monkeypatch)

    async def check(call):
        return CheckResult("allow")

    env2.register(check=check, available=lambda: False)
    assert (await env2.calls.check(plugin_call())).decision == "deny"
    assert (await env2.calls.check(plugin_call(sk="agent:main:cron"))).decision == "deny"
    assert (await env2.calls.check(plugin_call(sk=None))).decision == "deny"


async def test_check_applies_the_arguments(monkeypatch):
    asked: list[int] = []

    async def check(call):
        asked.append(1)
        return CheckResult("allow")

    env2 = Env(monkeypatch)
    env2.register(check=check)
    assert (await env2.calls.check(plugin_call(args={"bad": 1}))).decision == "deny"
    assert (await env2.calls.check(plugin_call(args="x"))).decision == "deny"
    assert asked == []


async def test_check_fails_closed_on_errors_slow_handlers_and_odd_answers(monkeypatch, caplog):
    env = Env(monkeypatch)
    answers = iter([RuntimeError("token=hunter2"), "allow", CheckResult("maybe")])  # type: ignore[arg-type]

    async def check(call):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    env.register(check=check)
    with caplog.at_level(logging.DEBUG):
        results = [await env.calls.check(plugin_call()) for _ in range(3)]
    assert [r.to_plugin()["decision"] for r in results] == ["deny", "deny", "deny"]
    assert "hunter2" not in caplog.text


async def test_check_times_out_as_deny(monkeypatch):
    monkeypatch.setattr(calls_mod, "CHECK_TIMEOUT_S", 0.05)
    env = Env(monkeypatch)

    async def check(call):
        await asyncio.sleep(5)
        return CheckResult("allow")

    env.register(check=check)
    assert (await env.calls.check(plugin_call())).decision == "deny"
    assert CHECK_TIMEOUT_S < 10  # under the plugin's own 10 s


def test_check_result_is_bounded_and_odd_decisions_deny():
    big = CheckResult("approval", "t" * 500, "d" * 5000, "r" * 5000).to_plugin()
    assert len(big["title"]) == 80 and len(big["description"]) == 512 and len(big["reason"]) == 200
    assert CheckResult("allow").to_plugin() == {"decision": "allow"}
    assert CheckResult("nope").to_plugin()["decision"] == "deny"  # type: ignore[arg-type]


# --- a check tool never runs without the verdict of its check (M2) --------------------------------


def _checking(env: Env, *decisions: str) -> None:
    answers = iter(decisions)

    async def check(call):
        return CheckResult(next(answers), title="t")  # type: ignore[arg-type]

    env.register(check=check)


async def test_a_check_tool_without_a_prior_verdict_does_not_run(monkeypatch):
    env = Env(monkeypatch)
    _checking(env, "allow")
    assert (await env.calls.handle(plugin_call())).error == "not_approved"
    assert env.seen == []
    # even with a grant: an approval is not a verdict
    env.grants[(HOUSE_SK, "tc-1", "ha_like")] = APPROVER
    assert (await env.calls.handle(plugin_call())).error == "not_approved"
    assert env.seen == []


async def test_an_allow_verdict_is_single_use(monkeypatch):
    env = Env(monkeypatch)
    _checking(env, "allow")
    await env.calls.check(plugin_call())
    assert (await env.calls.handle(plugin_call())).ok and len(env.seen) == 1
    assert (await env.calls.handle(plugin_call())).error == "not_approved" and len(env.seen) == 1


async def test_an_approval_verdict_needs_the_grant(monkeypatch):
    env = Env(monkeypatch)
    _checking(env, "approval", "approval")
    await env.calls.check(plugin_call())
    assert (await env.calls.handle(plugin_call())).error == "not_approved"  # no grant taken
    assert env.seen == []
    await env.calls.check(plugin_call())
    env.grants[(HOUSE_SK, "tc-1", "ha_like")] = APPROVER
    assert (await env.calls.handle(plugin_call())).ok
    assert env.seen[-1].approver == APPROVER


async def test_a_verdict_expires(monkeypatch):
    env = Env(monkeypatch)
    _checking(env, "allow", "allow")
    await env.calls.check(plugin_call())
    env.now += calls_mod.VERDICT_TTL_S + 1
    assert (await env.calls.handle(plugin_call())).error == "not_approved"
    await env.calls.check(plugin_call())
    env.now += calls_mod.VERDICT_TTL_S - 1
    assert (await env.calls.handle(plugin_call())).ok  # a 120 s approval still fits


async def test_a_verdict_is_for_one_session_call_and_tool(monkeypatch):
    env = Env(monkeypatch)
    _checking(env, "allow", "allow")
    await env.calls.check(plugin_call(tool_call_id="tc-1"))
    assert (await env.calls.handle(plugin_call(tool_call_id="tc-2"))).error == "not_approved"
    assert (await env.calls.handle(plugin_call(tool_call_id=None))).error == "not_approved"
    assert env.seen == []
    # a check without a tool call id leaves nothing to find
    await env.calls.check(plugin_call(tool_call_id=None))
    assert env.calls._verdicts.keys() == {(HOUSE_SK, "tc-1", "ha_like")}
    assert (await env.calls.handle(plugin_call(tool_call_id="tc-1"))).ok


async def test_a_verdict_is_bound_to_the_checked_arguments(monkeypatch):
    env = Env(monkeypatch)
    _checking(env, "approval", "approval")
    await env.calls.check(plugin_call(args={"entity_id": "light.x"}))
    env.grants[(HOUSE_SK, "tc-1", "ha_like")] = APPROVER
    # same toolCallId, other arguments: the approval does not cover them, and the verdict is gone
    assert (await env.calls.handle(plugin_call(args={"entity_id": "lock.y"}))).error == "not_approved"
    assert env.seen == [] and env.calls._verdicts == {}
    assert (await env.calls.handle(plugin_call(args={"entity_id": "light.x"}))).error == "not_approved"
    # identical arguments (key order does not count) still run
    await env.calls.check(plugin_call(args={"entity_id": "light.x"}))
    env.grants[(HOUSE_SK, "tc-1", "ha_like")] = APPROVER
    assert (await env.calls.handle(plugin_call(args={"entity_id": "light.x"}))).ok
    assert [c.args for c in env.seen] == [{"entity_id": "light.x"}]


def test_args_digest_is_canonical():
    digest = calls_mod._args_digest
    assert digest({"a": 1, "b": "ñ"}) == digest({"b": "ñ", "a": 1})
    assert digest({"a": 1}) != digest({"a": 2}) and digest({"a": 1}) != digest({"a": "1"})
    assert digest({"a": object()}) is None


async def test_deny_and_failed_checks_leave_no_verdict(monkeypatch):
    env = Env(monkeypatch)
    _checking(env, "deny", "maybe")
    await env.calls.check(plugin_call())
    await env.calls.check(plugin_call())
    assert env.calls._verdicts == {}
    assert (await env.calls.handle(plugin_call())).error == "not_approved"


async def test_verdicts_are_bounded_and_the_oldest_goes_first(monkeypatch):
    env = Env(monkeypatch)

    async def check(call):
        return CheckResult("allow")

    env.register(check=check)
    for i in range(calls_mod.MAX_VERDICTS + 10):
        await env.calls.check(plugin_call(tool_call_id=f"tc-{i}"))
    assert len(env.calls._verdicts) == calls_mod.MAX_VERDICTS
    assert (HOUSE_SK, "tc-0", "ha_like") not in env.calls._verdicts
    assert (HOUSE_SK, f"tc-{calls_mod.MAX_VERDICTS + 9}", "ha_like") in env.calls._verdicts


# --- checks count against the cap and are bounded as a whole (L3, L4) ------------------------------


async def test_checks_count_against_the_gateway_cap(monkeypatch):
    env = Env(monkeypatch)
    release = asyncio.Event()

    async def check(call):
        await release.wait()
        return CheckResult("allow")

    env.register(check=check)
    tasks = [
        asyncio.create_task(env.calls.check(plugin_call(tool_call_id=f"tc-{i}")))
        for i in range(MAX_GATEWAY_IN_FLIGHT)
    ]
    for _ in range(100):
        if env.calls._gateway_in_flight == MAX_GATEWAY_IN_FLIGHT:
            break
        await asyncio.sleep(0.01)
    busy = await env.calls.check(plugin_call(tool_call_id="extra"))
    assert busy.decision == "deny" and busy.reason == "busy"
    assert (await env.calls.handle(plugin_call())).error == "device_busy"
    release.set()
    assert all(r.decision == "allow" for r in await asyncio.gather(*tasks))
    assert env.calls._gateway_in_flight == 0


async def test_a_slow_actor_lookup_is_inside_the_check_timeout(monkeypatch):
    monkeypatch.setattr(calls_mod, "CHECK_TIMEOUT_S", 0.05)
    env = Env(monkeypatch)

    async def check(call):
        return CheckResult("allow")

    env.register(check=check)

    async def slow_actor(call, conversation):
        await asyncio.sleep(5)

    monkeypatch.setattr(env.calls, "_actor", slow_actor)
    started = time.monotonic()
    res = await env.calls.check(plugin_call())
    assert res.decision == "deny" and time.monotonic() - started < 2
    assert env.calls._gateway_in_flight == 0 and env.calls._verdicts == {}


async def test_the_check_debug_log_never_prints_an_unvalidated_decision(monkeypatch, caplog):
    env = Env(monkeypatch)

    async def check(call):
        return CheckResult("token=hunter2")  # type: ignore[arg-type]

    env.register(check=check)
    with caplog.at_level(logging.DEBUG):
        assert (await env.calls.check(plugin_call())).to_plugin()["decision"] == "deny"
    assert "hunter2" not in caplog.text


# --- a device never serves a gateway family (M1) -------------------------------------------------


def test_parse_catalog_refuses_the_static_ha_family_even_if_the_plugin_knows_it():
    body = {"family": "ha", "tools": []}
    known = {"ha": frozenset({"ha_like"})}
    with pytest.raises(CatalogInvalid) as e:
        parse_catalog(body, known)
    assert (e.value.field, e.value.error) == ("family", "reserved")
    assert parse_catalog({"family": "tv", "tools": []}, {"tv": frozenset()}).family == "tv"


def test_a_registered_gateway_family_is_reserved_too():
    catalog = ToolCatalog()

    async def handler(call):
        return None

    assert catalog.reserved_families() == RESERVED_FAMILIES
    catalog.register_gateway_tool("cams", spec(), handler)
    assert catalog.reserved_families() == RESERVED_FAMILIES | {"cams"}
    with pytest.raises(CatalogInvalid) as e:
        parse_catalog(
            {"family": "cams", "tools": []}, {"cams": frozenset()}, catalog.reserved_families()
        )
    assert e.value.error == "reserved"
    device = Client(id="d1", key_hash="h", is_active=True, user_id=None, home_id="home", scopes=frozenset())
    # defence in depth: `put` refuses it too and registers nothing
    assert catalog.put(device, DeviceCatalog("cams", (spec("cam_x"),), ()), 0.0) == ["family_not_allowed"]
    assert catalog.snapshot(0.0) == [(GatewayProvider("cams"), catalog.gateway_tool("ha_like").spec, True)]  # type: ignore[union-attr]
