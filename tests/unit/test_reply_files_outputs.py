"""What the agent writes to hand over a file (its `MEDIA:` line, a path, OpenClaw's address and ids) is for the
gateway: every way out is walked with the same real turns: both kinds of client, both voices, /v1, the history,
the titles and the logs of every level. `/speech` and the bytes: `test_attachments_route.py`, `test_openclaw_media.py`."""

import asyncio
import copy
import json
import logging
from pathlib import Path

import pytest

from fogar_gateway.core.logging import configure_logging
from fogar_gateway.models.schemas import Client, ClientConfig
from fogar_gateway.services import channel as channel_module
from fogar_gateway.services import events as ev
from fogar_gateway.services.channel import ChannelHub
from fogar_gateway.services.conversations import (
    ConversationIndex,
    SessionConversation,
    history_messages,
)
from fogar_gateway.services.openclaw.dispatcher import FrameDispatcher
from fogar_gateway.services.openclaw.registry import TurnRegistry
from tests.fakes.bridge import notify_device_is, sent, wait_until
from tests.fakes.speech import FakeTts
from tests.unit.test_channel_runs import CONVERSATION, SK, _Orchestrator, lifecycle

FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures/openclaw_reply_files.json").read_text())
CASES = [k for k in FIXTURE if k != "_"]
NEVER = ("/srv", "MEDIA", "outgoing", "Ticket", "artifact_", "---0000", "agent/work")
READ = "/srv/agent/work/notas.md"  # what another tool was asked to read: a step shows it, it is no delivery


@pytest.fixture
def every_log(caplog):
    """The gateway's own logging, with every level and every logger open."""
    names = ("", "fogar_gateway", "httpx", "httpcore")
    before = {n: logging.getLogger(n).level for n in names}
    handlers = logging.getLogger().handlers[:]
    configure_logging("text")
    logging.getLogger().addHandler(caplog.handler)
    for name in ("", "fogar_gateway"):
        logging.getLogger(name).setLevel(logging.DEBUG)
    yield caplog
    logging.getLogger().handlers[:] = handlers
    for name, level in before.items():
        logging.getLogger(name).setLevel(level)


def _tool_frames(run_id):
    """The `message` tool at work, which the capture (a client without `tool-events`) did not get."""
    data = {"name": "message", "toolCallId": "call-1"}
    details = {"sourceReply": {"text": "Aquí va el PDF.", "mediaUrl": "/srv/agent/out/informe---00000000-0000-4000-8000-000000000004.pdf"}}
    for step in (
        {"phase": "start", "args": {"action": "send", "media": "/srv/agent/work/informe.pdf"}},
        {"phase": "result", "isError": False, "result": {
            "content": [{"type": "text", "text": json.dumps(details)}], "details": details}},
    ):
        yield {"type": "event", "event": "session.tool",
               "payload": {"sessionKey": SK, "runId": run_id, "data": data | step}}


def _frames(case, one_by_one):
    """Its frames on the test's key; `one_by_one`: every delta letter by letter, the worst cut."""
    for frame in copy.deepcopy(case["frames"]):
        payload = frame["payload"] | {"sessionKey": SK}
        delta = payload.get("deltaText")
        if one_by_one and isinstance(delta, str) and not payload.get("replace"):
            said = _text(payload.get("message"))
            before = said[: len(said) - len(delta)] if said.endswith(delta) else None
            for i, letter in enumerate(delta):
                piece = {k: v for k, v in payload.items() if k != "message"} | {"deltaText": letter}
                if before is not None:
                    piece["message"] = {"role": "assistant", "content": [
                        {"type": "text", "text": before + delta[: i + 1]}]}
                yield {"type": "event", "event": frame["event"], "payload": piece}
            continue
        yield {"type": "event", "event": frame["event"], "payload": payload}


def _text(message):
    content = message.get("content") if isinstance(message, dict) else None
    return "".join(p.get("text", "") for p in content if isinstance(p, dict)) if isinstance(content, list) else ""


@pytest.mark.parametrize("one_by_one", [False, True], ids=["as-they-came", "letter-by-letter"])
@pytest.mark.parametrize("how", ["ws", "events", "v1", "push"])
@pytest.mark.parametrize("name", CASES)
async def test_nothing_that_leaves_tells_where_a_file_was(make_bridge, monkeypatch, every_log, name, how, one_by_one):
    monkeypatch.setattr(channel_module, "FILES_WAIT_S", 0.05)
    monkeypatch.setattr(channel_module, "REPLY_WAIT_S", 0.05)
    monkeypatch.setattr(channel_module, "FILES_POLL_S", 0.01)
    case = FIXTURE[name]
    run_id = next(f["payload"]["runId"] for f in case["frames"] if "runId" in f["payload"])
    orchestrator = _Orchestrator(history={"messages": case["history"]})

    async def send(*_, **__):
        return run_id

    orchestrator.send = send
    index, turns = ConversationIndex(), TurnRegistry()
    index.add(CONVERSATION)
    hub = ChannelHub(index=index, turn_registry=turns, orchestrator=orchestrator)
    dispatcher = FrameDispatcher(turns, hub)
    voice, other_voice, v1 = FakeTts(), FakeTts(), []
    tv = make_bridge(
        client=Client(id="tv", key_hash="k", is_active=True), client_id="tv", orchestrator=orchestrator,
        turn_registry=turns, channel_hub=hub, output_mode=("text", "audio"), tts=voice,
        conversation=SessionConversation(CONVERSATION, explicit=True))
    tv, ws = tv if isinstance(tv, tuple) else (tv, tv.client_ws)
    channel = hub.get(SK)
    events = ev.EventHub(hub, tts=lambda: other_voice)
    device = events.open(Client(id="web", key_hash="k", is_active=True, home_id=CONVERSATION.home_id),
                         ClientConfig(), audio=True)
    listener = device.listen()
    hub.sessions_of, hub.notify_device = events.sessions_of, notify_device_is("web")

    asked = None
    if how == "ws":
        await tv.turns.start_user_turn("a")
    elif how == "events":
        await channel.send_user_message(device.adapter_for(channel), "a")
        device.mark_speak(run_id, channel)
    elif how == "v1":
        asked = asyncio.create_task(channel.send_exclusive(
            "a", by_client_id="ha", by_name="HA", sink=lambda e: v1.append(repr(e))))
        await wait_until(lambda: run_id in channel._runs)
    else:  # the capture starts at the reply; a run nobody asked for starts with this
        await dispatcher.dispatch(lifecycle(run_id, "start"))
    for frame in [*(_tool_frames(run_id) if name == "message_tool" else ()), *_frames(case, one_by_one)]:
        await dispatcher.dispatch(frame)
    await channel.push_idle()
    await wait_until(lambda: any('"turn_end"' in line for _, line in device._buffer))
    await wait_until(lambda: ws.of("turn_end"))
    if asked is not None:
        await asyncio.wait_for(asked, 1)
    await sent(tv)

    live = []
    while not listener.queue.empty():
        live.append(listener.queue.get_nowait())
    spoken = ["".join(s.text) for v in (voice, other_voice) for s in v.streams]
    history = history_messages(case["history"]) + history_messages(
        [f["payload"]["message"] for f in case["frames"] if f["event"] == "session.message"])
    out = {
        "ws": repr(ws.sent), "events": repr(list(device._buffer)), "live": repr(live), "voice": repr(spoken),
        "v1": repr(v1), "history": json.dumps(history), "logs": every_log.text,
        "records": repr([(r.msg, r.args) for r in every_log.records]), "turns": repr(ws.of("turn_start")),
    }
    for way, text in out.items():
        text = text.replace(READ, "")
        for secret in NEVER:
            assert secret not in text, (way, secret)
    # It did go through: what was walked is not empty.
    assert ws.of("turn_end") and len(ws.of("turn_start")) == len(ws.of("turn_end")) == 1
    if ws.of("token"):
        assert len(v1 if how == "v1" else spoken) > 0
        assert "".join(t["text"] for t in ws.of("token")).strip()
    events.close_all()
    await tv.close_all()
    await hub.aclose(1.0)
