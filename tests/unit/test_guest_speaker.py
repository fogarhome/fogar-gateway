"""A guest on a device (`speaker_role: "guest"`, docs/client-protocol.md §4) only gets the tools of the
very device it speaks on (the TV and its music): nothing of the house (`ha_*`), nothing about people
(reminders and notices, presence, speaking through other devices) and no other device's tools. The
gateway decides it at every call, with a stable reason (`guest_speaker`), never from the text."""

import asyncio
from types import SimpleNamespace

import pytest

from fogar_gateway.services.authz import Actor
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.tools.calls import PluginCall
from fogar_gateway.services.tools.catalog import GatewayProvider
from fogar_gateway.services.tools.policy import decide
from tests.unit.test_approval_origin import UNLOCK, _env
from tests.unit.test_ha_agent_tools import SK, seen  # noqa: F401
from tests.unit.test_tools_calls import (
    ADMIN_APPROVER,
    HOUSE_SK,
    MINE_SK,
    Env,
    call,
    client,
    spec,
    until_published,
)

HOUSE = Conversation("house", "panel", "main", HOUSE_SK, "panel", None, "home", None)


def _speaker(device: str | None, speaker=None) -> Actor:
    return Actor("unknown", "member", "home", None, device, frozenset(), "agent", "t", speaker=speaker)


@pytest.mark.parametrize("family", ["ha", "reminders"])
def test_a_guest_gets_no_gateway_tool(family):
    assert decide(HOUSE, GatewayProvider(family), spec("x"), _speaker("tv1")).effect == "allow"
    denied = decide(HOUSE, GatewayProvider(family), spec("x"), _speaker("tv1", "guest"))
    assert (denied.effect, denied.reason) == ("deny", "guest_speaker")


def test_a_guest_gets_only_the_tools_of_the_device_it_speaks_on():
    assert decide(HOUSE, client("tv1"), spec(), _speaker("tv1", "guest")).effect == "allow"
    other = decide(HOUSE, client("tv2"), spec(), _speaker("tv1", "guest"))
    assert (other.effect, other.reason) == ("deny", "guest_speaker")
    nobody = decide(HOUSE, client("tv1"), spec(), _speaker(None, "guest"))
    assert (nobody.effect, nobody.reason) == ("deny", "guest_speaker")
    # A member on that device, as always.
    assert decide(HOUSE, client("tv2"), spec(), _speaker("tv1", "member")).effect == "allow"


def _guest_turn(env: Env, sk: str, by: str) -> None:
    env.turn(sk, by=by, run_id="r1")
    env.turns[sk].speaker_role = "guest"


async def test_a_guest_turn_uses_its_tv(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client("tv1"))
    _guest_turn(env, HOUSE_SK, "tv1")
    task = asyncio.create_task(env.calls.handle(call(sk=HOUSE_SK)))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": {"ok": 1}})
    assert (await task).ok
    assert env.audits[-1][0].speaker == "guest"


async def test_a_guest_turn_does_not_use_another_device(monkeypatch):
    env = Env(monkeypatch)
    dev = env.provide(client("tv1"))
    _guest_turn(env, HOUSE_SK, "remote-tv")  # the guest speaks on another device
    result = await env.calls.handle(call(sk=HOUSE_SK))
    assert (result.ok, result.error) == (False, "not_allowed")
    assert dev.published == []
    assert env.audits[-1][1].reason == "guest_speaker"


async def test_a_guest_on_a_persons_device_does_not_use_their_other_devices(monkeypatch):
    env = Env(monkeypatch)
    notes = env.provide(client("mac1", user="u1"), spec("notes_add"))
    _guest_turn(env, MINE_SK, "tv-of-u1")
    result = await env.calls.handle(call("notes_add", sk=MINE_SK))
    assert (result.ok, result.error) == (False, "not_allowed")
    assert notes.published == []


async def test_a_guest_turn_does_not_touch_the_house(seen, monkeypatch):  # noqa: F811
    turn = SimpleNamespace(
        id="turno", ended=False, by_client_id="tele", by_name="Tele", run_id="r1", joined=set(),
        speaker_role="guest",
    )
    env = _env(monkeypatch, turn)
    check = await env.calls.check(env.plugin_call(UNLOCK, "tc-1"))
    assert check.decision == "deny"
    result = await env.calls.handle(env.plugin_call({"entity_id": "lock.entrada", "action": "lock"}, "tc-2"))
    assert not result.ok
    overview = await env.calls.handle(PluginCall("p", "ha_overview", {}, SK, "main", "r1", "tc-3"))
    assert (overview.ok, overview.error) == (False, "not_allowed")


def test_a_guest_turn_with_messages_of_another_device_gets_no_device_tool():
    """A guest on «mac» whose message may be in the turn «tv» opened: which device is the
    guest's is not known, so none."""
    mixed = Actor(
        "unknown", "member", "home", None, "tv1", frozenset(), "agent", "t", speaker="guest",
        joined=frozenset({"tv1", "mac"}),
    )
    denied = decide(HOUSE, client("tv1"), spec(), mixed)
    assert (denied.effect, denied.reason) == ("deny", "guest_speaker")
    alone = Actor(
        "unknown", "member", "home", None, "tv1", frozenset(), "agent", "t", speaker="guest",
        joined=frozenset({"tv1"}),
    )
    assert decide(HOUSE, client("tv1"), spec(), alone).effect == "allow"


async def test_a_guest_joined_from_another_device_does_not_use_the_tv(monkeypatch):
    env = Env(monkeypatch)
    tv = env.provide(client("tv1"))
    _guest_turn(env, HOUSE_SK, "tv1")
    env.turns[HOUSE_SK].joined = {"mac"}
    result = await env.calls.handle(call(sk=HOUSE_SK))
    assert (result.ok, result.error) == (False, "not_allowed")
    assert tv.published == []


async def test_an_approved_sensitive_tool_of_another_device_is_still_refused_to_a_guest(monkeypatch):
    """With a grant the call is decided as whoever approved, but the turn is still a guest's."""
    env = Env(monkeypatch)
    other = env.provide(client("tv2"), spec("tv_screenshot", level="sensitive"))
    _guest_turn(env, HOUSE_SK, "tv1")
    env.grants[(HOUSE_SK, "tc-1")] = ADMIN_APPROVER
    result = await env.calls.handle(call("tv_screenshot"))
    assert not result.ok
    assert other.published == []
    assert env.audits[-1][1].reason == "guest_speaker"


async def test_an_approved_sensitive_tool_of_its_own_device_still_works_for_a_guest(monkeypatch):
    env = Env(monkeypatch)
    own = env.provide(client("tv1"), spec("tv_screenshot", level="sensitive"))
    _guest_turn(env, HOUSE_SK, "tv1")
    env.grants[(HOUSE_SK, "tc-1")] = ADMIN_APPROVER
    task = asyncio.create_task(env.calls.handle(call("tv_screenshot")))
    ev = await until_published(own)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": {}})
    assert (await task).ok
