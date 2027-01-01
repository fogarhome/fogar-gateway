"""«Stop» and «send now» while a turn only waits for its files: the same as with a turn whose run is over and
that waits for nothing. The voice stops and what is behind is what gets stopped."""

import asyncio

import pytest

from fogar_gateway.models.schemas import Client, ClientConfig
from fogar_gateway.services import channel as channel_module
from fogar_gateway.services import events as ev
from fogar_gateway.services.channel import ChannelHub
from fogar_gateway.services.conversations import ConversationIndex, SessionConversation
from fogar_gateway.services.openclaw.dispatcher import FrameDispatcher
from fogar_gateway.services.openclaw.registry import TurnRegistry
from tests.fakes.bridge import wait_until
from tests.fakes.speech import FakeTts, FakeTtsStream
from tests.unit.test_channel_files import LINE, SAVED, said
from tests.unit.test_channel_runs import (
    CONVERSATION,
    SK,
    _Orchestrator,
    delta,
    feed,
    final,
    lifecycle,
)


class _Endless(FakeTts):
    """A voice still sounding when someone cuts it."""

    async def connect(self, voice, speed, client_id):
        stream = _EndlessStream()
        self.streams.append(stream)
        return stream


class _EndlessStream(FakeTtsStream):
    async def get_audio_stream(self):
        while not self.closed:
            yield b"\x01\x02" * 8
            await asyncio.sleep(0.005)


@pytest.fixture(autouse=True)
def slow_files(monkeypatch):
    monkeypatch.setattr(channel_module, "FILES_WAIT_S", 5.0)  # what a cut does, it does before
    monkeypatch.setattr(channel_module, "FILES_POLL_S", 0.01)


def gateway(orchestrator):
    index, turns = ConversationIndex(), TurnRegistry()
    index.add(CONVERSATION)
    hub = ChannelHub(index=index, turn_registry=turns, orchestrator=orchestrator)
    return hub, turns, FrameDispatcher(turns, hub)


async def scene(make_bridge, *, files, audio):
    """r1 said it all (its voice sounds) and r2 waits behind it."""
    orchestrator = _Orchestrator(history={"messages": []})
    hub, turns, dispatcher = gateway(orchestrator)
    voice = _Endless()
    bridge, ws = make_bridge(
        client=Client(id="tv", key_hash="k", is_active=True), client_id="tv", orchestrator=orchestrator,
        turn_registry=turns, channel_hub=hub, output_mode=("text", "audio") if audio else ("text",), tts=voice,
        conversation=SessionConversation(CONVERSATION, explicit=True))
    channel = hub.get(SK)
    await bridge.turns.start_user_turn("a")
    await feed(dispatcher, channel, lifecycle("r1", "start"), delta("r1", "Toma."))
    if audio:
        await wait_until(lambda: any(isinstance(m, bytes) for m in ws.sent))
    await bridge.turns.start_user_turn("b")
    text = f"Toma.\n{LINE}" if files else "Toma."
    await feed(dispatcher, channel, said(text), final("r1", text), lifecycle("r1", "end"))
    assert (channel._closing is not None) is files
    await bridge._sender.flush()
    return orchestrator, bridge, ws, channel, voice, dispatcher


async def after(bridge, ws, orchestrator, voice):
    await wait_until(lambda: ws.of("turn_end"))
    await bridge._sender.flush()
    states = {m["id"]: m["state"] for m in ws.of("message")}
    return [e["reason"] for e in ws.of("turn_end")], states["r2"], orchestrator.aborted, [s.closed for s in voice.streams]


@pytest.mark.parametrize("files", [False, True])
@pytest.mark.parametrize("how, audio, expected", [
    # The voice still sounds: «stop» stops it, and only it.
    ("cancel", True, (["cancelled"], "pending", [], [True])),
    ("cancel", False, (["done"], "withdrawn", ["r2"], [])),
    ("interrupt", True, (["interrupted"], "withdrawn", ["r2"], [True])),
    ("interrupt", False, (["done"], "withdrawn", ["r2"], [])),
    ("send", True, (["interrupted"], "withdrawn", ["r2"], [True])),
    ("send", False, (["done"], "withdrawn", ["r2"], [])),
])
async def test_a_cut_is_the_same_with_files_on_their_way(make_bridge, how, audio, expected, files):
    orchestrator, bridge, ws, channel, voice, _ = await scene(make_bridge, files=files, audio=audio)
    if how == "cancel":
        bridge.turns.cancel_sends()
        await bridge.turns.cancel("cancelled")
    elif how == "interrupt":
        await bridge.turns.interrupt_now()
    else:
        await bridge.turns.start_user_turn("c", interrupt=True)
    assert channel._closing is None
    await wait_until(lambda: all(s.closed for s in voice.streams))
    assert await after(bridge, ws, orchestrator, voice) == expected
    heard = len([m for m in ws.sent if isinstance(m, bytes)])
    await asyncio.sleep(0.05)
    assert len([m for m in ws.sent if isinstance(m, bytes)]) == heard


async def test_a_send_that_is_refused_cuts_nothing_of_the_others(make_bridge):
    _, bridge, ws, channel, _, _ = await scene(make_bridge, files=True, audio=False)
    waiting = channel._closing
    bridge.turns.denied_agents = ["main"]
    await bridge.turns.start_user_turn("c", interrupt=True)
    await wait_until(lambda: ws.of("turn_end")[-1:] and ws.of("turn_end")[-1]["reason"] == "error")
    assert channel._closing is waiting and not waiting.ended


async def test_what_was_said_keeps_its_files_when_it_is_only_read(make_bridge):
    _, bridge, ws, _, _, _ = await scene(make_bridge, files=True, audio=False)
    await bridge.turns.cancel("cancelled")
    await wait_until(lambda: ws.of("turn_end"))
    assert ws.of("turn_end")[0]["attachments"] == [
        {k: v for k, v in SAVED.items() if k not in ("index", "mime", "size")}
        | {"index": None, "mime": "application/octet-stream", "size": 0, "error": "attachment_pending"}]


async def test_a_stop_reaches_a_send_that_has_no_answer_yet(make_bridge):
    """Nothing is ahead of it: the turn that waits for its files is over (`nothing_ahead`)."""
    orchestrator, bridge, ws, channel, _, _ = await scene(make_bridge, files=True, audio=False)
    await channel.withdraw("r2")
    orchestrator.ack.clear()
    bridge.turns.submit_send("c")
    await wait_until(lambda: channel._acks == 1)
    bridge.turns.cancel_sends()
    await bridge.turns.cancel("cancelled")
    orchestrator.ack.set()
    await wait_until(lambda: "r3" in orchestrator.aborted)
    await bridge._sender.flush()
    assert all(m["id"] != "r3" for m in ws.of("message"))


@pytest.mark.parametrize("reason", ["cancelled", "interrupted"])
async def test_the_voice_of_a_device_without_websocket_stops_too(reason):
    orchestrator = _Orchestrator(history={"messages": []})
    hub, _, dispatcher = gateway(orchestrator)
    voice = _Endless()
    events = ev.EventHub(hub, tts=lambda: voice)
    device = events.open(Client(id="web", key_hash="k", is_active=True, home_id=CONVERSATION.home_id), ClientConfig())
    listener = device.listen()
    channel = hub.get_or_create(CONVERSATION)
    device.attach(channel)
    await channel.send_user_message(device.adapter_for(channel), "a")
    device.mark_speak("r1", channel)
    await feed(dispatcher, channel, lifecycle("r1", "start"), delta("r1", "Toma."), said(f"Toma.\n{LINE}"), final("r1", "Toma."))
    await wait_until(lambda: any('"audio"' in line for _, line in list(listener.queue._queue)))
    if reason == "cancelled":
        await channel.cancel("cancelled", expected=channel.current_turn)
    else:
        await channel.interrupt_now()
    await wait_until(lambda: any('"turn_end"' in line for _, line in device._buffer))
    end = next(line for _, line in device._buffer if '"turn_end"' in line)
    assert f'"reason": "{reason}"' in end or f'"reason":"{reason}"' in end
    await wait_until(lambda: all(s.closed for s in voice.streams))
    assert channel.current_turn is None
    device.close()


async def test_a_cut_turn_that_fails_tells_its_failure(make_bridge):
    """Only a whole reply takes the reason of the cut."""
    _, bridge, ws, channel, _, _ = await scene(make_bridge, files=True, audio=True)
    turn = channel._closing
    channel._mark_cancel(turn, "cancelled")
    channel.end_turn(turn, "error")
    await wait_until(lambda: ws.of("turn_end"))
    assert ws.of("turn_end")[0]["reason"] == "error"


async def test_a_cut_turn_that_fails_tells_its_failure_without_websocket():
    hub, _, dispatcher = gateway(_Orchestrator(history={"messages": []}))
    events = ev.EventHub(hub, tts=_Endless)
    device = events.open(Client(id="web", key_hash="k", is_active=True, home_id=CONVERSATION.home_id), ClientConfig())
    channel = hub.get_or_create(CONVERSATION)
    device.attach(channel)
    await channel.send_user_message(device.adapter_for(channel), "a")
    device.mark_speak("r1", channel)
    await feed(dispatcher, channel, lifecycle("r1", "start"), delta("r1", "Toma."))
    turn = channel.current_turn
    channel._mark_cancel(turn, "cancelled")
    channel.end_turn(turn, "error")
    await wait_until(lambda: any('"turn_end"' in line for _, line in device._buffer))
    assert '"reason":"error"' in next(line for _, line in device._buffer if '"turn_end"' in line).replace(": ", ":")
    device.close()
