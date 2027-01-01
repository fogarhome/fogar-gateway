"""The files of a turn, live: `turn_end` waits for OpenClaw to save them, and nothing else waits for it. Real
frames and rows of OpenClaw 2026.12.22 (`openclaw_reply_files.json`), through a real dispatcher and channel."""

import asyncio
import copy
import json
import time
from pathlib import Path

import pytest

from fogar_gateway.services import channel as channel_module
from fogar_gateway.services.attachments import stored_attachments
from tests.fakes.bridge import wait_until
from tests.unit.test_channel_runs import (
    SK,
    _channel,
    _event,
    _Orchestrator,
    _Subscriber,
    delta,
    feed,
    final,
    lifecycle,
)

FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures/openclaw_reply_files.json").read_text())
PDF = {"type": "attachment", "attachment": {
    "artifactId": "art-1", "label": "informe.pdf", "mimeType": "application/pdf", "sizeBytes": 193}}
SAVED = {"message_id": "a7", "index": 0, "name": "informe.pdf", "mime": "application/pdf", "size": 193}
WAITING = {"message_id": "a7", "index": None, "name": "informe.pdf", "mime": "application/octet-stream", "size": 0,
           "error": "attachment_pending"}
LINE = "MEDIA:/srv/a/informe.pdf"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(channel_module, "FILES_WAIT_S", 0.3)
    monkeypatch.setattr(channel_module, "FILES_POLL_S", 0.01)
    monkeypatch.setattr(channel_module, "REPLY_WAIT_S", 0.1)


class _Ends(_Subscriber):
    """Its `end` carries what the `turn_end` would."""

    def on_turn_end(self, turn, reason):
        self.got.append(("end", reason, turn.end_fields(reason)))

    @property
    def ends(self):
        return [e[1:] for e in self.got if e[0] == "end"]

    @property
    def text(self):
        return "".join(e[1] for e in self.got if e[0] == "token")

    @property
    def kinds(self):
        return [e[0] for e in self.got if e[0] in ("start", "end")]


def setup(history=None):
    orchestrator = _Orchestrator(history=history)
    hub, channel, _, dispatcher = _channel(orchestrator)
    subscriber = _Ends()
    channel.subscribe(subscriber)
    return orchestrator, hub, channel, subscriber, dispatcher


def row(*blocks, run="r1", oc_id="a7"):
    content = [{"type": "text", "text": b} if isinstance(b, str) else b for b in blocks]
    return {"role": "assistant", "content": content, "__openclaw": {"id": oc_id, "runId": run}}


def said(*blocks, run="r1", oc_id="a7"):
    return _event("session.message", {"messageId": oc_id, "message": row(*blocks, run=run, oc_id=oc_id)})


def rows(*items):
    return {"messages": list(items)}


async def a_reply_with_a_file(channel, subscriber, dispatcher):
    """r1 said it all and its file is not saved yet: its turn is open, waiting."""
    await channel.send_user_message(subscriber, "a")
    await feed(dispatcher, channel, lifecycle("r1", "start"), delta("r1", "Toma."), said(f"Toma.\n{LINE}"),
               final("r1", "Toma."), lifecycle("r1", "end"))
    assert subscriber.ends == [] and channel._runs == {}


@pytest.mark.parametrize("name, text, names, with_text", [
    ("reply_with_image_and_document", "Los dos.", ["grafico.png", "informe.pdf"], True),
    ("file_only_reply", "", ["informe.pdf"], False),
    ("some_files_refused", "Tres.", ["dibujo.svg", "grafico.png", "gastos.csv", "no-existe.pdf"], True),
    ("file_before_a_tool_call", "Te la dejo.\n\nListo.", ["grafico.png"], True),
    ("claude_cli_two_files", "Dos.", ["grafico.png", "gastos.csv"], True),
])
async def test_a_real_turn_ends_with_its_files(name, text, names, with_text):
    """The history is still raw when the turn is over, as it was live."""
    case = FIXTURE[name]
    run_id = next(f["payload"]["runId"] for f in case["frames"] if "runId" in f["payload"])
    raw = [f["payload"]["message"] for f in case["frames"] if f["event"] == "session.message"]
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows(*raw))
    replies = [r for r in case["history"] if r["role"] == "assistant"]

    async def send(*_, **__):
        return run_id

    orchestrator.send = send
    await channel.send_user_message(subscriber, "a")
    for frame in case["frames"]:
        if frame["event"] == "sessions.changed":
            continue
        await dispatcher.dispatch({"type": "event", "event": frame["event"], "payload": {**frame["payload"], "sessionKey": SK}})
    await channel.push_idle()
    await wait_until(lambda: len(orchestrator.reads) > 1)
    assert subscriber.kinds == ["start"]
    orchestrator.history = {"messages": case["history"]}
    await wait_until(lambda: subscriber.ends)
    ((reason, fields),) = subscriber.ends
    assert reason == "done" and subscriber.text.rstrip() == text
    assert [a["name"] for a in fields["attachments"]] == names
    assert {a["message_id"] for a in fields["attachments"]} <= {r["__openclaw"]["id"] for r in replies}
    assert ("message_id" in fields) == with_text
    assert "/srv" not in str(subscriber.got) and "MEDIA" not in str(subscriber.got)
    await hub.aclose(1.0)


async def test_two_devices_get_the_same_end():
    _, hub, channel, one, dispatcher = setup(rows(row("Toma.", PDF)))
    other = _Ends("mac")
    channel.subscribe(other)
    await a_reply_with_a_file_saved(channel, one, dispatcher)
    assert one.ends == other.ends == [("done", {"message_id": "a7", "attachments": [SAVED]})]
    await hub.aclose(1.0)


async def a_reply_with_a_file_saved(channel, subscriber, dispatcher):
    await a_reply_with_a_file(channel, subscriber, dispatcher)
    await wait_until(lambda: subscriber.ends)


async def test_a_turn_without_files_reads_nothing_and_ends_at_once():
    orchestrator, hub, channel, subscriber, dispatcher = setup()
    await channel.send_user_message(subscriber, "a")
    await feed(dispatcher, channel, delta("r1", "Hola"), said("Hola"), final("r1", "Hola"))
    assert subscriber.ends == [("done", {"message_id": "a7"})] and orchestrator.reads == []
    await hub.aclose(1.0)


@pytest.mark.parametrize("history", [rows(row(f"Toma.\n{LINE}")), rows(), RuntimeError("SECRETO"), {"messages": 3}])
async def test_a_file_that_does_not_come_is_pending_and_the_turn_ends_all_the_same(history, caplog):
    orchestrator, hub, channel, subscriber, dispatcher = setup(history)
    start = time.monotonic()
    await a_reply_with_a_file_saved(channel, subscriber, dispatcher)
    assert subscriber.ends == [("done", {"message_id": "a7", "attachments": [WAITING]})]
    assert time.monotonic() - start < 1 and orchestrator.aborted == []
    assert "informe" not in caplog.text and "SECRETO" not in caplog.text
    await hub.aclose(1.0)


async def test_openclaw_that_does_not_answer_holds_nothing():
    orchestrator, hub, channel, subscriber, dispatcher = setup()

    async def never(*_, **__):
        await asyncio.Event().wait()

    orchestrator.request = never
    await a_reply_with_a_file_saved(channel, subscriber, dispatcher)
    assert subscriber.ends == [("done", {"message_id": "a7", "attachments": [WAITING]})]
    await hub.aclose(1.0)


async def test_a_read_that_comes_late_does_not_change_the_end():
    orchestrator, hub, channel, subscriber, dispatcher = setup()
    answer = asyncio.Event()

    async def slow(*_, **__):
        await answer.wait()
        return rows(row("Toma.", PDF))

    orchestrator.request = slow
    await a_reply_with_a_file(channel, subscriber, dispatcher)
    turn = channel.current_turn
    await asyncio.sleep(0)
    await channel.cancel("cancelled")
    answer.set()
    await asyncio.sleep(0.05)
    assert subscriber.ends == [("done", turn.end_fields("done"))]
    assert subscriber.ends[0][1]["attachments"] == [WAITING]
    await hub.aclose(1.0)


async def test_a_v1_message_does_not_wait_for_the_files_of_another_turn():
    """/v1 waits for calm, and a turn whose run is over is no reason to."""
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows())
    await a_reply_with_a_file(channel, subscriber, dispatcher)
    asked = asyncio.create_task(channel.send_exclusive("b", by_client_id="ha", by_name="HA", sink=lambda e: None))
    await asyncio.wait_for(wait_until(lambda: "r2" in channel._runs), 0.1)
    assert subscriber.ends == [("done", {"message_id": "a7", "attachments": [WAITING]})]
    await feed(dispatcher, channel, delta("r2", "Otra"), final("r2", "Otra"))
    assert (await asked).error is None and subscriber.kinds == ["start", "end"] * 2
    await hub.aclose(1.0)


async def test_a_v1_message_already_waiting_does_not_wait_for_the_files():
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows())
    await channel.send_user_message(subscriber, "a")
    await feed(dispatcher, channel, delta("r1", "Toma."), said(f"Toma.\n{LINE}"))
    asked = asyncio.create_task(channel.send_exclusive("b", by_client_id="ha", by_name="HA", sink=lambda e: None))
    await asyncio.sleep(0.01)
    await feed(dispatcher, channel, final("r1", "Toma."))
    await asyncio.wait_for(wait_until(lambda: "r2" in channel._runs), 0.1)
    await feed(dispatcher, channel, final("r2", "Otra"))
    assert (await asked).error is None and subscriber.kinds == ["start", "end"] * 2
    await hub.aclose(1.0)


async def test_another_turn_cuts_the_wait():
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows(row(LINE)))
    await a_reply_with_a_file(channel, subscriber, dispatcher)
    await channel.send_user_message(subscriber, "b")
    assert subscriber.ends == []  # sent, not started
    await feed(dispatcher, channel, lifecycle("r2", "start"), delta("r2", "Otra"), final("r2", "Otra"))
    assert [e for e in subscriber.got if e[0] in ("start", "end")] == [
        ("start", "user", "r1"), ("end", "done", {"message_id": "a7", "attachments": [WAITING]}),
        ("start", "user", "r2"), ("end", "done", {})]
    await asyncio.sleep(0.05)
    assert subscriber.kinds == ["start", "end"] * 2 and orchestrator.aborted == []
    await hub.aclose(1.0)


async def test_a_turn_already_waiting_does_not_wait_for_files():
    _, hub, channel, subscriber, dispatcher = setup(rows(row(LINE)))
    await channel.send_user_message(subscriber, "a")
    await feed(dispatcher, channel, delta("r1", "Toma."))
    await channel.send_user_message(subscriber, "b")
    await feed(dispatcher, channel, lifecycle("r2", "start"), said(f"Toma.\n{LINE}"), final("r1", "Toma."))
    assert subscriber.kinds == ["start", "end", "start"]
    assert subscriber.ends[0][1]["attachments"] == [WAITING]
    await feed(dispatcher, channel, final("r2", "Otra"))
    assert subscriber.kinds == ["start", "end"] * 2
    await hub.aclose(1.0)


async def test_a_reply_of_only_files_waits_behind_the_open_turn():
    """Its first frame is the empty `final`: it opens a turn, so it waits for the one that is open."""
    _, hub, channel, subscriber, dispatcher = setup(rows(row(PDF, run="r2", oc_id="b7")))
    await channel.send_user_message(subscriber, "a")
    await feed(dispatcher, channel, delta("r1", "Hola"))
    await channel.send_user_message(subscriber, "b")
    await feed(dispatcher, channel, said(LINE, run="r2", oc_id="b7"), final("r2"))
    assert subscriber.kinds == ["start"]
    await feed(dispatcher, channel, final("r1", "Hola"))
    await wait_until(lambda: len(subscriber.ends) == 2)
    assert subscriber.ends[1] == ("done", {"attachments": [{**SAVED, "message_id": "b7"}]})
    await hub.aclose(1.0)


@pytest.mark.parametrize("push", [False, True])
async def test_a_push_starts_over_a_turn_that_waits(push):
    """Also over another push: two of different runs, one behind the other."""
    _, hub, channel, subscriber, dispatcher = setup(rows())
    if push:
        await feed(dispatcher, channel, lifecycle("p1", "start"), delta("p1", "Toma."), said(f"Toma.\n{LINE}", run="p1"),
                   lifecycle("p1", "end"), final("p1", "Toma."))
        assert subscriber.kinds == ["start"]
    else:
        await a_reply_with_a_file(channel, subscriber, dispatcher)
    await feed(dispatcher, channel, lifecycle("p2", "start"), delta("p2", "Aviso"), final("p2", "Aviso"))
    assert subscriber.kinds == ["start", "end"] * 2
    assert subscriber.ends == [("done", {"message_id": "a7", "attachments": [WAITING]}), ("done", {})]
    await hub.aclose(1.0)


async def test_a_push_of_only_a_file_ends_with_it():
    _, hub, channel, subscriber, dispatcher = setup(rows(row(PDF, run="p1")))
    await feed(dispatcher, channel, lifecycle("p1", "start"), said(LINE, run="p1"), final("p1"), lifecycle("p1", "end"))
    await wait_until(lambda: subscriber.ends)
    assert subscriber.ends == [("done", {"attachments": [SAVED]})] and subscriber.text == ""
    await hub.aclose(1.0)


async def test_the_reply_of_a_cron_with_a_file():
    """Its message comes after the empty `final` and names no run: only its own id tells its row."""
    saved = row("Buenos días.", PDF)
    del saved["__openclaw"]["runId"]
    _, hub, channel, subscriber, dispatcher = setup(rows(saved))
    await feed(dispatcher, channel, lifecycle("p1", "start"), lifecycle("p1", "end"), final("p1"))
    message = said(f"Buenos días.\n{LINE}")
    del message["payload"]["message"]["__openclaw"]["runId"]
    await feed(dispatcher, channel, message)
    await wait_until(lambda: subscriber.ends)
    assert subscriber.text.rstrip() == "Buenos días."
    assert subscriber.ends == [("done", {"message_id": "a7", "attachments": [SAVED]})]
    await hub.aclose(1.0)


@pytest.mark.parametrize("reason", ["cancelled", "interrupted"])
async def test_stopping_a_turn_that_only_waits_for_its_files_ends_it_whole(reason):
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows())
    await a_reply_with_a_file(channel, subscriber, dispatcher)
    assert await channel.cancel(reason) is None
    assert subscriber.ends == [("done", {"message_id": "a7", "attachments": [WAITING]})]
    assert orchestrator.aborted == [] and channel.current_turn is None
    await channel.push_idle()
    assert subscriber.kinds == ["start", "end"]
    await hub.aclose(1.0)


async def test_a_dropped_connection_does_not_break_a_whole_reply():
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows())
    await a_reply_with_a_file(channel, subscriber, dispatcher)
    orchestrator.history = RuntimeError("caída")
    hub.connection_lost("orchestrator_disconnected")
    await wait_until(lambda: subscriber.ends)
    assert subscriber.ends == [("done", {"message_id": "a7", "attachments": [WAITING]})]
    assert not [e for e in subscriber.got if e[0] == "error"]
    await hub.aclose(1.0)


async def test_closing_the_channel_while_it_waits():
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows())
    await a_reply_with_a_file(channel, subscriber, dispatcher)
    await hub.aclose(1.0)
    assert subscriber.ends == [("closed", {"message_id": "a7"})] and orchestrator.aborted == []


@pytest.mark.parametrize("frame, reason", [
    (_event("chat", {"runId": "r1", "state": "aborted"}), "cancelled"),
    (_event("chat", {"runId": "r1", "state": "error", "errorMessage": "x"}), "error"),
])
async def test_a_turn_that_does_not_finish_only_tells_what_had_arrived(frame, reason):
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows())
    await channel.send_user_message(subscriber, "a")
    await feed(dispatcher, channel, delta("r1", "Toma."), said(f"Toma.\n{LINE}"), frame)
    assert subscriber.ends == [(reason, {"message_id": "a7"})] and orchestrator.reads == []
    await hub.aclose(1.0)


async def test_v1_does_not_wait_for_the_files():
    _, hub, channel, subscriber, dispatcher = setup(rows())
    text = []
    asked = asyncio.create_task(channel.send_exclusive(
        "a", by_client_id="ha", by_name="HA", sink=lambda e: text.append(getattr(e, "text", ""))))
    await wait_until(lambda: "r1" in channel._runs)
    await feed(dispatcher, channel, delta("r1", "Toma."), said(f"Toma.\n{LINE}"), final("r1", f"Toma.\n{LINE}"))
    outcome = await asyncio.wait_for(asked, 0.1)
    assert outcome.error is None and subscriber.ends == [] and "".join(text).rstrip() == "Toma."
    await wait_until(lambda: subscriber.ends)
    await hub.aclose(1.0)


# -- the `message` tool ---------------------------------------------------------------------


def tool(phase, **data):
    return _event("session.tool", {"runId": "r1", "data": {"phase": phase, "name": "message", "toolCallId": "c1", **data}})


SENT = tool("result", isError=False, result={
    "content": [{"type": "text", "text": "Sent visible reply"}],
    "details": {"sourceReply": {"text": "Aquí va.", "mediaUrl": "/srv/out/informe---00000000-0000-4000-8000-000000000002.pdf"}}})


async def _tool_sends(channel, subscriber, dispatcher, *before):
    await channel.send_user_message(subscriber, "a")
    await feed(dispatcher, channel, lifecycle("r1", "start"), *before, tool("start", args={"media": "/srv/a/informe.pdf"}), SENT)


async def test_the_message_tool_speaks_in_its_place_and_its_file_is_in_the_end():
    _, hub, channel, subscriber, dispatcher = setup(rows(row("Va."), row("Aquí va.", PDF, oc_id="m1"), row("Listo.", oc_id="a8")))
    await _tool_sends(channel, subscriber, dispatcher, delta("r1", "Va."))
    assert subscriber.text == "Va.\n\nAquí va."
    await feed(dispatcher, channel, final("r1", "Va.\n\nListo."))
    await wait_until(lambda: subscriber.ends)
    assert subscriber.text == "Va.\n\nAquí va.\n\nListo."
    assert subscriber.ends == [("done", {"message_id": "a8", "attachments": [{**SAVED, "message_id": "m1"}]})]
    assert "/srv" not in str(subscriber.got)
    await hub.aclose(1.0)


async def test_the_message_tool_alone():
    _, hub, channel, subscriber, dispatcher = setup(rows(row("Aquí va.", PDF, oc_id="m1")))
    await _tool_sends(channel, subscriber, dispatcher)
    await feed(dispatcher, channel, final("r1"))
    await wait_until(lambda: subscriber.ends)
    assert subscriber.text == "Aquí va."
    assert subscriber.ends == [("done", {"message_id": "m1", "attachments": [{**SAVED, "message_id": "m1"}]})]
    await hub.aclose(1.0)


async def test_a_stopped_turn_keeps_what_the_tool_had_already_sent():
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows(row("Aquí va.", PDF, oc_id="m1")))
    await _tool_sends(channel, subscriber, dispatcher)
    await wait_until(lambda: channel.current_turn.files)
    await channel.cancel("cancelled")
    assert subscriber.ends == [("cancelled", {"message_id": "m1", "attachments": [{**SAVED, "message_id": "m1"}]})]
    assert orchestrator.aborted == ["r1"]
    await hub.aclose(1.0)


async def test_a_failed_send_is_no_file():
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows())
    await channel.send_user_message(subscriber, "a")
    await feed(dispatcher, channel, tool("start", args={"media": "/srv/a/no.pdf"}),
               tool("result", isError=True, result={"content": [], "details": {"status": "error"}}),
               delta("r1", "No pude."), final("r1", "No pude."))
    assert subscriber.ends == [("done", {})] and orchestrator.reads == []
    await hub.aclose(1.0)


async def test_the_message_tool_through_claude_cli():
    """Its text comes in the reply, once; its file, in the end."""
    _, hub, channel, subscriber, dispatcher = setup(rows(row("Aquí va.", PDF, oc_id="m1")))
    await channel.send_user_message(subscriber, "a")
    args = {"action": "send", "message": "Aquí va.", "media": "/srv/a/informe.pdf"}
    sent = [{"type": "text", "text": "Sent visible reply to the current source conversation via internal-ui."}]
    await feed(dispatcher, channel, lifecycle("r1", "start"), tool("start", args=args),
               tool("result", args=args, isError=False, result={"content": sent}),
               delta("r1", "Aquí va."), final("r1", "Aquí va."))
    await wait_until(lambda: subscriber.ends)
    assert subscriber.text == "Aquí va."
    assert subscriber.ends == [("done", {"message_id": "m1", "attachments": [{**SAVED, "message_id": "m1"}]})]
    await hub.aclose(1.0)


# -- one reader for a turn, and what comes behind the `message` tool ------------------------


async def test_many_sends_are_one_reading_at_a_time():
    """The `message` tool may send many files: they are read together, never once each."""
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows())
    now, most = 0, 0

    async def request(*_, **__):
        nonlocal now, most
        now += 1
        most = max(most, now)
        await asyncio.sleep(0.01)
        now -= 1
        return rows(*(row("", {"type": "attachment", "attachment": {**PDF["attachment"], "label": f"{i}.pdf"}}, oc_id=f"m{i}")
                      for i in range(30)))

    orchestrator.request = request
    await channel.send_user_message(subscriber, "a")
    await feed(dispatcher, channel, lifecycle("r1", "start"), *(
        tool("result", isError=False, result={"details": {"sourceReply": {"mediaUrl": f"/srv/out/{i}.pdf"}}}) for i in range(30)))
    await feed(dispatcher, channel, final("r1"))
    await wait_until(lambda: subscriber.ends)
    assert most == 1
    ((reason, fields),) = subscriber.ends
    assert reason == "done" and [f["name"] for f in fields["attachments"]] == [f"{i}.pdf" for i in range(30)]
    assert all("error" not in f for f in fields["attachments"])
    await hub.aclose(1.0)


async def test_a_reading_under_way_goes_on_for_the_turn_that_ends():
    """Its last file is told while an earlier one is being read: the end waits for it, and comes."""
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows())
    await _tool_sends(channel, subscriber, dispatcher)
    assert channel.current_turn._reading
    await feed(dispatcher, channel, said(f"Toma.\n{LINE}"), final("r1", f"Toma.\n{LINE}"))
    assert subscriber.ends == []
    orchestrator.history = rows(row("Aquí va.", PDF, oc_id="m1"), row("Toma.", PDF))
    await wait_until(lambda: subscriber.ends)
    assert [f["message_id"] for f in subscriber.ends[0][1]["attachments"]] == ["m1", "a7"]
    await hub.aclose(1.0)


async def test_two_files_with_the_same_name_are_two():
    _, hub, channel, subscriber, dispatcher = setup(rows(row("Aquí va.", PDF, oc_id="m1")))
    second = tool("result", isError=False, result={"details": {"sourceReply": {"mediaUrl": "/srv/otra/informe.pdf"}}})
    await _tool_sends(channel, subscriber, dispatcher)
    await feed(dispatcher, channel, second, final("r1"))
    await wait_until(lambda: subscriber.ends)
    files = subscriber.ends[0][1]["attachments"]
    assert [(f["name"], f.get("error")) for f in files] == [("informe.pdf", None), ("informe.pdf", "attachment_pending")]
    assert "/srv" not in str(subscriber.got)
    await hub.aclose(1.0)


async def test_one_file_told_as_a_path_and_as_an_address_is_one():
    _, hub, channel, subscriber, dispatcher = setup(rows(row("Toma.", PDF)))
    await channel.send_user_message(subscriber, "a")
    urls = _event("agent", {"runId": "r1", "stream": "assistant", "data": {"mediaUrls": ["file:///srv/a/mi%20informe.pdf"]}})
    text = "Toma.\n[x](sandbox:/srv/a/mi%20informe.pdf)"
    await feed(dispatcher, channel, urls, said(text), final("r1", text))
    assert list(channel.current_turn.announced) == ["/srv/a/mi informe.pdf"]
    await wait_until(lambda: subscriber.ends)
    await hub.aclose(1.0)


async def test_a_turn_never_tells_more_than_two_hundred_files():
    _, hub, channel, subscriber, dispatcher = setup(rows())
    await channel.send_user_message(subscriber, "a")
    text = "\n".join(f"MEDIA:/srv/a/{i}.pdf" for i in range(500))
    await feed(dispatcher, channel, said(text), final("r1", text))
    await wait_until(lambda: subscriber.ends)
    assert len(subscriber.ends[0][1]["attachments"]) == 200
    await hub.aclose(1.0)


def _no_run(event):
    del event["payload"]["message"]["__openclaw"]["runId"]
    return event


def _sent_by(run, text="Aquí va."):
    event = copy.deepcopy(SENT)
    event["payload"]["runId"] = run
    event["payload"]["data"]["result"]["details"]["sourceReply"]["text"] = text
    return event


async def test_the_reply_of_a_cron_that_used_the_message_tool_is_not_lost():
    """Its `final` brings no text; its reply comes just behind, perhaps after the copy of what the tool said."""
    _, hub, channel, subscriber, dispatcher = setup(rows(row("Aquí va.", PDF, oc_id="m1", run="p1")))
    await feed(dispatcher, channel, lifecycle("p1", "start"), _sent_by("p1"), lifecycle("p1", "end"), final("p1"))
    assert subscriber.ends == [] and subscriber.text == "Aquí va."
    await feed(dispatcher, channel, _no_run(said("Aquí va.", PDF, oc_id="m1")), _no_run(said("Buenos días.")))
    await wait_until(lambda: subscriber.ends)
    assert subscriber.text == "Aquí va.\n\nBuenos días." and subscriber.kinds == ["start", "end"]
    await hub.aclose(1.0)


IMAGE = {"type": "image", "artifactId": "art-2", "alt": "plano.png", "mimeType": "image/png", "width": 9, "height": 7,
         "sizeBytes": 5}
NAMED = {"type": "attachment", "attachment": {"kind": "document", "label": "informe.pdf", "mimeType": "application/pdf"}}
A_CRON = (lifecycle("p1", "start"), lifecycle("p1", "end"), final("p1"))


@pytest.mark.parametrize("text, blocks, errors", [
    ("Toma.", [], []), ("Toma.", [IMAGE], [None]), ("", [IMAGE], [None]),
    ("Toma.\ninforme.pdf", [NAMED], ["attachment_not_delivered"]),
    ("Toma.\ninforme.pdf", [IMAGE, NAMED], [None, "attachment_not_delivered"]),
])
@pytest.mark.parametrize("used_the_tool", [False, True])
async def test_the_reply_of_a_cron_ends_with_the_files_of_its_row(text, blocks, errors, used_the_tool, monkeypatch):
    """Its line is gone and its row comes whole (2026.12.22, live): as in the history, and without waiting."""
    monkeypatch.setattr(channel_module, "REPLY_WAIT_S", 60)
    monkeypatch.setattr(channel_module, "FILES_WAIT_S", 60)
    reply = _no_run(said(*[text] * bool(text), *blocks))
    tool = row("Aquí va.", PDF, oc_id="m1", run="p1")
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows(tool, reply["payload"]["message"]))
    if used_the_tool:
        await feed(dispatcher, channel, A_CRON[0], _sent_by("p1"))
        await wait_until(lambda: channel._push.files)
        await feed(dispatcher, channel, *A_CRON[1:], said("Aquí va.", PDF, oc_id="m1", run="p1"))
    else:
        await feed(dispatcher, channel, *A_CRON)
    assert subscriber.ends == []
    await feed(dispatcher, channel, reply)
    ((reason, end),) = subscriber.ends  # at once
    files = [f for f in end.get("attachments", []) if f["message_id"] == "a7"]
    assert reason == "done" and [f.get("error") for f in files] == errors
    assert files == [{"message_id": "a7", **f} for f in stored_attachments(reply["payload"]["message"])]
    assert len(end.get("attachments", [])) == len(blocks) + used_the_tool
    if not used_the_tool:
        assert not [m for m, _ in orchestrator.reads if m == "chat.history"]
    await hub.aclose(1.0)


async def test_what_the_message_tool_sent_is_not_the_reply_of_the_cron():
    """The late copy of a file sent with no words: its row names the run, a cron's reply names none."""
    _, hub, channel, subscriber, dispatcher = setup(rows(row(PDF, oc_id="m1", run="p1")))
    await feed(dispatcher, channel, A_CRON[0], _sent_by("p1", ""), *A_CRON[1:], said(PDF, oc_id="m1", run="p1"))
    assert subscriber.ends == []
    await feed(dispatcher, channel, _no_run(said("Buenos días.")))
    await wait_until(lambda: subscriber.ends)
    assert subscriber.text == "Buenos días." and [f["message_id"] for f in subscriber.ends[0][1]["attachments"]] == ["m1"]
    await hub.aclose(1.0)


async def test_a_reading_under_way_does_not_drop_the_files_of_the_reply(monkeypatch):
    """It began before the reply came: what it brings does not have that row."""
    orchestrator, hub, channel, subscriber, dispatcher = setup(rows())
    await feed(dispatcher, channel, A_CRON[0], _sent_by("p1"), *A_CRON[1:], _no_run(said("Toma.", IMAGE)))
    assert subscriber.ends == []  # the other one is not there yet
    orchestrator.history = rows(row("Aquí va.", PDF, oc_id="m1", run="p1"))
    await wait_until(lambda: subscriber.ends)
    assert [f["name"] for f in subscriber.ends[0][1]["attachments"]] == ["informe.pdf", "plano.png"]
    await hub.aclose(1.0)


async def test_a_cron_that_only_used_the_message_tool_ends_soon():
    """There is no reply to come: a moment, never TURN_TIMEOUT_S."""
    _, hub, channel, subscriber, dispatcher = setup(rows(row("Aquí va.", PDF, oc_id="m1", run="p1")))
    await feed(dispatcher, channel, lifecycle("p1", "start"), _sent_by("p1"), lifecycle("p1", "end"), final("p1"))
    await wait_until(lambda: subscriber.ends)
    assert subscriber.text == "Aquí va." and subscriber.ends[0][0] == "done"
    await hub.aclose(1.0)


async def test_a_message_does_not_wait_for_the_reply_of_a_cron(monkeypatch):
    monkeypatch.setattr(channel_module, "REPLY_WAIT_S", 60)
    _, hub, channel, subscriber, dispatcher = setup(rows(row("Aquí va.", PDF, oc_id="m1", run="p1")))
    await feed(dispatcher, channel, lifecycle("p1", "start"), _sent_by("p1"), lifecycle("p1", "end"), final("p1"))
    await channel.send_user_message(subscriber, "a")
    await feed(dispatcher, channel, lifecycle("r1", "start"), delta("r1", "Hola."))
    assert subscriber.kinds == ["start", "end", "start"]
    await hub.aclose(1.0)
