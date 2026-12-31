"""The files of a reply in the history (`attachments.py`, `history_messages`), from real rows of OpenClaw
2026.12.22 (`openclaw_reply_files.json`)."""

import json
from pathlib import Path

import pytest

from fogar_gateway.services.attachments import (
    LIMITS,
    Runs,
    find_stored,
    stored_attachments,
)
from fogar_gateway.services.conversations import history_messages
from fogar_gateway.services.openclaw.models import ToolCallEvent

FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures/openclaw_reply_files.json").read_text())
NEVER = ("/srv", "MEDIA", "artifact", "outgoing", "/api/")
RUN = "run-1"
PDF = {"type": "attachment", "attachment": {
    "artifactId": "a-1", "label": "informe.pdf", "mimeType": "application/pdf", "sizeBytes": 193}}


def said(*blocks, saved=None, **row):
    content = [{"type": "text", "text": b} if isinstance(b, str) else b for b in blocks]
    meta = {"id": "m1", "runId": RUN} | ({"recordTimestampMs": saved} if saved is not None else {})
    return {"role": "assistant", "content": content, "__openclaw": meta, **row}


def replies(rows, **kw):
    messages = history_messages(rows, **kw)
    assert not any(n in json.dumps(messages, default=str) for n in NEVER)
    return [m for m in messages if m["role"] == "assistant"]


def test_the_files_of_a_reply_are_as_a_persons():
    (reply,) = replies(FIXTURE["reply_with_image_and_document"]["history"])
    assert reply["text"] == "Los dos." and reply["attachments"] == [
        {"index": 0, "name": "grafico.png", "mime": "image/png", "size": 837, "width": 320, "height": 200},
        {"index": 1, "name": "informe.pdf", "mime": "application/pdf", "size": 193}]


def test_a_reply_that_is_only_a_file_is_a_message_with_its_own_steps():
    rows = FIXTURE["file_only_reply"]["history"]
    call = {"role": "assistant", "content": [{"type": "toolCall", "id": "c1", "name": "read", "arguments": {}}]}
    after = {"role": "assistant", "content": [{"type": "text", "text": "Otra cosa"}]}
    first, second = replies([rows[0], call, rows[1], after])
    assert (first["text"], [a["name"] for a in first["attachments"]]) == ("", ["informe.pdf"])
    assert [s["name"] for s in first["steps"]] == ["read"] and first["id"]
    assert (second["text"], second["steps"], "attachments" in second) == ("Otra cosa", [], False)


def test_each_refused_file_says_why():
    (reply,) = replies(FIXTURE["some_files_refused"]["history"])
    by_name = {a["name"]: a for a in reply["attachments"]}
    assert [a["index"] for a in reply["attachments"]] == [0, 1, 2, 3]
    assert {n: a.get("error") for n, a in by_name.items()} == {
        "dibujo.svg": "attachment_not_allowed", "grafico.png": None, "gastos.csv": None,
        "no-existe.pdf": "attachment_not_delivered"}
    assert by_name["dibujo.svg"]["mime"] == "application/octet-stream" and by_name["dibujo.svg"]["size"] == 0


@pytest.mark.parametrize("code, name, error", [
    ("file-too-large", "a.pdf", "attachment_too_large"), ("delivery-failed", "a.pdf", "attachment_not_delivered"),
    ("invalid-reference", "archivo", "attachment_not_allowed"), ("algo-nuevo", "a.pdf", "attachment_not_delivered"),
    (["raro"], "a.pdf", "attachment_not_delivered"),
])
def test_openclaw_s_codes(code, name, error):
    label = "Media not attached" if code == "invalid-reference" else "a.pdf"
    (file,) = stored_attachments(said({"type": "attachment_error", "attachment": {"code": code, "label": label}}))
    assert (file["name"], file["error"], file["index"]) == (name, error, 0)


def test_odd_blocks():
    big = LIMITS["total_bytes"] + 1
    files = stored_attachments(said(
        {"type": "image", "url": "x"}, {"type": "attachment"}, {"type": "attachment", "attachment": {"artifactId": 3}}, 7,
        {"type": "attachment", "attachment": {"url": "/srv/a/voz.wav", "kind": "audio", "label": "voz.wav"}},
        {"type": "audio", "artifactId": "a-2", "fileName": "voz.wav", "mimeType": "audio/wav", "sizeBytes": 844},
        "Audio reply",
        {"type": "image", "artifactId": "a-3", "alt": "../b.svg", "mimeType": ["raro"], "width": 3, "sizeBytes": big}))
    assert files == [
        {"index": 0, "name": "voz.wav", "mime": "application/octet-stream", "size": 844},
        {"index": 1, "name": "b.svg", "mime": "application/octet-stream", "size": big, "error": "attachment_too_large"}]


def test_a_document_openclaw_only_names():
    """What a cron leaves of a document (2026.12.22, live): its name and nothing to read it with."""
    row = said("Toma.\ninforme.pdf", {"type": "attachment", "attachment": {
        "kind": "document", "label": "informe.pdf", "mimeType": "application/pdf"}})
    (file,) = stored_attachments(row)
    assert file == {"index": 0, "name": "informe.pdf", "mime": "application/pdf", "size": 0,
                    "error": "attachment_not_delivered"}
    found = find_stored({"messages": [row]}, row["__openclaw"]["id"], 0)
    assert found is not None and found[:2] == (file, "")  # with nothing to ask OpenClaw for


def test_the_message_tool():
    rows = FIXTURE["message_tool"]["history"]
    (reply,) = replies(rows)
    assert reply["text"] == "Aquí va el PDF." and [a["name"] for a in reply["attachments"]] == ["informe.pdf"]
    (step,) = reply["steps"]
    assert '"media": "informe.pdf"' in step["input"]


def test_the_live_step_of_the_message_tool():
    start = ToolCallEvent.from_session_tool_payload({
        "phase": "start", "name": "message", "toolCallId": "c", "args": {"action": "send", "media": "/srv/a/x.png"}})
    end = ToolCallEvent.from_session_tool_payload({
        "phase": "result", "name": "message", "toolCallId": "c", "isError": True,
        "result": {"content": [{"type": "text", "text": "File not found: /srv/a/x.png"}]}})
    assert start.args == {"action": "send", "media": "x.png"} and (end.result, end.is_error) == (None, True)
    # An argument text that is not JSON could carry anything.
    row = {"role": "assistant", "content": [
        {"type": "toolCall", "id": "c", "name": "message", "arguments": '{"media": "/srv/a'}, {"type": "text", "text": "a"}]}
    assert history_messages([row])[0]["steps"][0]["input"] is None


@pytest.mark.parametrize("name", ["message", "mcp__openclaw__message", "mcp__mi servidor__message"])
def test_the_step_of_the_message_tool_says_only_how_it_went(name):
    """By the tool's own name, also when a client gets none of it."""
    (reply,) = history_messages([
        {"role": "assistant", "content": [{"type": "toolCall", "id": "c", "name": name, "arguments": {"media": "/srv/a/x.png"}}]},
        {"role": "toolResult", "toolCallId": "c", "isError": True, "content": "Not found: x.png in \\\\srv\\a, media://a"},
        {"role": "assistant", "content": [{"type": "text", "text": "No pude."}]}])
    (step,) = reply["steps"]
    assert (step["state"], step["output"]) == ("failed", None) and "srv" not in str(step)
    live = ToolCallEvent.from_session_tool_payload({"phase": "result", "name": name, "toolCallId": "c", "result": "/srv/a"})
    assert live.result is None


NOW = 1_000_000


@pytest.mark.parametrize("saved, going, error", [
    (NOW - 9_000, (), "attachment_pending"), (NOW - 10_000, (), "attachment_not_delivered"),
    (NOW - 60_000, {RUN}, "attachment_pending"), (None, (), "attachment_not_delivered"),
])
def test_a_line_openclaw_did_not_take_yet_or_never_will(saved, going, error):
    row = said("Toma.\nMEDIA:/srv/a/x.png\nMEDIA:/srv/a/x.png\nMEDIA:/srv/a/y.pdf", saved=saved)
    files = stored_attachments(row, Runs([row], going, NOW))
    assert files == [
        {"index": None if error == "attachment_pending" else n, "name": name,
         "mime": "application/octet-stream", "size": 0, "error": error}
        for n, name in enumerate(("x.png", "y.pdf"))]


@pytest.mark.parametrize("ago, error", [(9_000, "attachment_pending"), (10_000, "attachment_not_delivered")])
def test_a_row_that_names_no_run_counts_from_itself(ago, error):
    """The reply of a cron."""
    row, other = said("Toma.\nMEDIA:/srv/a/x.png", saved=NOW - ago), said("Otra.", saved=NOW)
    del row["__openclaw"]["runId"]
    assert stored_attachments(row, Runs([row, other], (), NOW))[0]["error"] == error


@pytest.mark.parametrize("label, name", [
    ("file:///srv/a%2Fmi%20informe.pdf", "mi informe.pdf"), ("https://ejemplo.com/x.pdf?token=1", "x.pdf"),
    ("/srv/a/x.pdf", "x.pdf"), ("100%25.pdf", "100%25.pdf"), ("", "archivo"),
])
def test_the_name_of_a_file_is_only_its_name(label, name):
    for kind, more in (("attachment", {"artifactId": "a"}), ("attachment_error", {"code": "read-failed"})):
        (file,) = stored_attachments(said({"type": kind, "attachment": {"label": label, **more}}))
        assert file["name"] == name


def test_one_file_handed_over_in_two_ways_is_one():
    row = said("MEDIA:/srv/a/mi informe.pdf\n[x](file:///srv/a/mi%20informe.pdf)", saved=0)
    assert len(stored_attachments(row, Runs([row], (), NOW))) == 1


def test_a_reply_of_too_many_files():
    row = said("\n".join(f"MEDIA:/srv/a/{i}.pdf" for i in range(300)), saved=0)
    assert len(stored_attachments(row, Runs([row], (), NOW))) == 200


def test_fields_of_another_type_break_nothing():
    for odd in ([], {}, 7):
        row = said("Toma.\nMEDIA:/srv/a/x.png", saved=0)
        row["__openclaw"]["runId"] = odd
        row["content"] += [{"type": odd, "text": "x"}, {"type": "attachment", "attachment": {"artifactId": odd, "mimeType": odd}}]
        (reply,) = history_messages([row])
        assert reply["text"] == "Toma." and [a["name"] for a in reply["attachments"]] == ["x.png"]


def test_the_ten_seconds_count_from_the_last_row_of_its_run():
    early = said("Va.\nMEDIA:/srv/a/x.png", saved=NOW - 60_000)
    late, other = said("Listo.", saved=NOW - 1_000), said("Otra.", saved=NOW)
    other["__openclaw"]["runId"] = "run-2"
    assert stored_attachments(early, Runs([early, late, other, None, {}], (), NOW))[0]["error"] == "attachment_pending"
    assert stored_attachments(early, Runs([early, other], (), NOW))[0]["error"] == "attachment_not_delivered"


def test_a_stopped_turn_says_nothing_of_what_did_not_arrive():
    early = said("Va.\nMEDIA:/srv/a/x.png", saved=NOW)
    cut = said("Y sig", PDF, openclawAbort={"aborted": True, "runId": RUN})
    first, second = replies([early, cut])
    assert first["text"] == "Va." and "attachments" not in first
    assert [a["name"] for a in second["attachments"]] == ["informe.pdf"]  # what did arrive stays


def test_the_line_of_a_run_that_never_delivers_is_a_file_that_did_not_arrive():
    (reply,) = replies(FIXTURE["background_run_never_delivered"]["history"])
    assert reply["text"] == "Ya está."
    assert [(a["index"], a["name"], a["error"]) for a in reply["attachments"]] == [
        (0, "informe.pdf", "attachment_not_delivered")]


def test_steps_keep_their_place_in_the_text_without_the_line():
    call = {"type": "toolCall", "id": "c1", "name": "read", "arguments": {}}
    (reply,) = replies([said("Va.\nMEDIA:/srv/a/x.png\nY ", call, "sigo.")])
    assert reply["text"] == "Va.\nY sigo." and reply["steps"][0]["at"] == len("Va.\nY ")
    (reply,) = replies([said("Va.", PDF, "Y", call, " sigo.")])
    assert reply["text"] == "Va.\nY sigo." and reply["steps"][0]["at"] == len("Va.\nY")


def test_a_person_may_write_the_line():
    (message,) = history_messages([{"role": "user", "content": "MEDIA:/srv/a/x.png", "__openclaw": {"id": "u"}}])
    assert message["text"] == "MEDIA:/srv/a/x.png" and "attachments" not in message


def test_finding_one_by_the_index_the_history_gave():
    history = {"messages": FIXTURE["some_files_refused"]["history"]}
    (reply,) = replies(history["messages"])
    for file in reply["attachments"]:
        shape, source, oc_id, by_agent = find_stored(history, reply["id"], file["index"])
        assert shape == file and oc_id == reply["id"] and bool(source) == ("error" not in file)
        assert by_agent
    assert find_stored(history, reply["id"], 4) is None and find_stored(history, reply["id"], -1) is None
    waiting = {"messages": [said("MEDIA:/srv/a/x.png")]}
    assert find_stored(waiting, "m1", 0, {RUN})[0]["error"] == "attachment_pending"
    assert find_stored(waiting, "m1", 0)[0]["error"] == "attachment_not_delivered"
