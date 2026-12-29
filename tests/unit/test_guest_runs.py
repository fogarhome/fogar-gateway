"""A guest's run stays a guest's even when its turn is not the open one: its frames
wait behind an open push, or its turn was cut (`cancel`, `interrupt`) while OpenClaw still runs it.
The agent's calls of that run (or with no `runId` while it is unfinished) are decided as a guest,
and an approval says where it was asked from. Real channel, OpenClaw fake in `queue` mode and the
real `ha` tools over a fake house."""

import asyncio
import json
from types import SimpleNamespace

from fogar_gateway.services.tools.calls import PluginCall, ToolCalls
from tests.fakes.bridge import wait_until
from tests.unit.test_approval_origin import UNLOCK
from tests.unit.test_channel_queue import SK, hub, openclaw, session, settle, turns_ended  # noqa: F401
from tests.unit.test_ha_agent_tools import CONV, FakeHome, _Env, ent, seen  # noqa: F401

LIGHT = {"entity_id": "light.salon", "action": "turn_on"}


def _ha(monkeypatch, channel) -> _Env:
    env = _Env(monkeypatch, FakeHome(ent("lock.entrada", "Entrada", area="entrada"), ent("light.salon", "Salón")))
    env.calls = ToolCalls(
        env.catalog, SimpleNamespace(device=lambda cid: None), SimpleNamespace(get=lambda sk: CONV),
        turn_of=lambda sk: channel.current_turn, run_of=lambda sk, run_id: channel.run_origin(run_id),
    )
    return env


def _send(ws, text, role):
    ws.inbox.put_nowait({
        "type": "websocket.message", "text": json.dumps({"type": "send", "text": text, "speaker_role": role}),
    })  # fmt: skip


def _call(args, run_id, tc="tc-1", tool="ha_act"):
    return PluginCall("p", tool, args, SK, "main", run_id, tc)


async def test_a_guest_run_waiting_behind_an_open_push_is_still_a_guest(session, hub, openclaw, seen, monkeypatch):  # noqa: F811
    tv, tv_ws = session("tv")
    reader = asyncio.create_task(tv._client_input_loop())
    await openclaw.push(SK, "aviso", end=False)
    await wait_until(lambda: hub.get(SK) is not None and hub.get(SK).current_turn is not None, timeout=5)
    channel = hub.get(SK)
    push = channel.current_turn
    _send(tv_ws, "hold-g", "guest")
    run_g = await openclaw.wait_running(SK)
    await wait_until(lambda: run_g in channel._runs and run_g in channel._deferred_runs, timeout=5)
    assert channel.current_turn is push

    env = _ha(monkeypatch, channel)
    actor = await env.calls._actor(_call(LIGHT, run_g), CONV)
    light = await env.calls.check(_call(LIGHT, run_g, "tc-2"))
    ran = await env.calls.handle(_call(LIGHT, run_g, "tc-2"))
    nameless = await env.calls._actor(_call(LIGHT, None), CONV)  # no `runId`: the open push's turn

    openclaw.release_run(run_g)
    await openclaw.push_end(SK)
    await turns_ended(tv_ws, 2)
    tv_ws.inbox.put_nowait({"type": "websocket.disconnect"})
    await reader
    await settle(tv)

    assert (actor.speaker, actor.device_id) == ("guest", "tv")
    assert light.decision == "deny" and not ran.ok
    assert nameless.speaker == "guest"  # the push it may have joined counts it too


async def test_a_guest_run_whose_turn_was_cut_is_still_a_guest(session, openclaw, seen, monkeypatch):  # noqa: F811
    tv, tv_ws = session("tv")
    reader = asyncio.create_task(tv._client_input_loop())
    _send(tv_ws, "hold-g", "guest")
    run_g = await openclaw.wait_running(SK)
    channel = tv.channel_hub.get(SK)
    await wait_until(lambda: channel.current_turn is not None, timeout=5)
    channel.end_turn(channel.current_turn, "cancelled")  # what `cancel` does before its chat.abort

    env = _ha(monkeypatch, channel)
    actor = await env.calls._actor(_call(LIGHT, run_g), CONV)
    light = await env.calls.check(_call(LIGHT, run_g, "tc-2"))
    without_id = await env.calls._actor(_call(LIGHT, None), CONV)

    openclaw.release_run(run_g)
    await wait_until(lambda: run_g not in channel._runs, timeout=5)
    late = await env.calls._actor(_call(LIGHT, run_g, "tc-3"), CONV)  # finished: still remembered
    tv_ws.inbox.put_nowait({"type": "websocket.disconnect"})
    await reader
    await settle(tv)

    assert actor.speaker == "guest" and light.decision == "deny"
    assert without_id.speaker == "guest"
    assert late.speaker == "guest"


async def test_the_approval_of_a_guest_run_says_its_device(session, openclaw, seen, monkeypatch):  # noqa: F811
    tv, tv_ws = session("tv")
    reader = asyncio.create_task(tv._client_input_loop())
    _send(tv_ws, "hold-m", "member")
    run_m = await openclaw.wait_running(SK)
    channel = tv.channel_hub.get(SK)
    await wait_until(lambda: channel.current_turn is not None, timeout=5)
    channel.end_turn(channel.current_turn, "cancelled")

    env = _ha(monkeypatch, channel)
    member = await env.calls._actor(_call(LIGHT, run_m), CONV)  # not a guest's run: as before
    check = await env.calls.check(_call(UNLOCK, run_m, "tc-4"))

    openclaw.release_run(run_m)
    await asyncio.sleep(0.2)
    tv_ws.inbox.put_nowait({"type": "websocket.disconnect"})
    await reader
    await settle(tv)

    assert member.speaker is None and member.device_id is None
    assert check.decision == "approval"
