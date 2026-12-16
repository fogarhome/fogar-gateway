# ruff: noqa: F811 — fixtures are imported from test_vocabulary_session
"""Learning by pairing (JGW 2026-12-15, G2 redesigned; D-V17..D-V19): the gateway remembers each
fogar final in memory and, when that person sends a message, pairs the two for the transcriber's
`POST /v1/vocabulary/candidates` (a fake one, respx). C-G14..C-G19, plus the privacy invariant:
the texts never reach a log, `audit_events` or the disk."""

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr
from sqlmodel import Session, select

from fogar_gateway.core.config import settings
from fogar_gateway.db.models import AuditEventRecord
from fogar_gateway.services import pending_dictations as pd
from fogar_gateway.services import vocabulary as vocab
from fogar_gateway.services import vocabulary_learning as learning
from tests.fakes.bridge import wait_until
from tests.fakes.orchestrator import OrchestratorEvent
from tests.integration.test_ha_control_api import _device
from tests.integration.test_vocabulary_session import (  # noqa: F401 — fixtures
    HOME,
    AppliedStt,
    _open,
    _take,
    dictation,
    people,
)

URL = "http://stt.test:8003/v1/vocabulary/candidates"
TOKEN = "Zq7Token"
# What changed (a candidate: it is stored and counted) and the rest of the sentence (context that
# must never be kept anywhere: the dictation and the message themselves).
HEARD, TERM = "Zq7Oido", "Zq7Main"
CONTEXT = ("Zq7Alfa", "Zq7Omega")
DICTATED = f"{CONTEXT[0]} haz un rebase sobre {HEARD} {CONTEXT[1]}"
EDITED = f"{CONTEXT[0]} haz un rebase sobre {TERM} {CONTEXT[1]}"
CANDIDATE = {"kind": "vocabulary", "heard": HEARD, "term": TERM, "confidence": 0.5}


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "TRANSCRIBER_WS_URL", "stt.test:8003")
    monkeypatch.setattr(settings, "TRANSCRIBER_TOKEN", SecretStr(TOKEN))


@pytest.fixture
def candidates(mock_services):
    """The fake transcriber, a route of the suite's respx router."""
    route = mock_services.post(URL)
    route.respond(200, json={"candidates": [CANDIDATE], "undone": []})
    route.answer = lambda body, status=200: route.respond(status, json=body)  # type: ignore[attr-defined]
    return route


@pytest.fixture
def conversation(dictation, mock_orchestrator):
    """A reply for whatever is sent, and one conversation per device (`conversation(headers)`)."""

    async def stream(text, session_key=None):
        yield OrchestratorEvent(type="token", content="ok")
        yield OrchestratorEvent(type="status", content="done")

    mock_orchestrator.stream_response = stream

    def make(headers) -> str:
        r = dictation.client.post("/conversations", json={}, headers=headers)
        assert r.status_code == 201, r.text
        return r.json()["id"]

    return make


def bearer(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}


def send(dictation, headers, conv, text, **extra):
    r = dictation.client.post(
        f"/conversations/{conv}/messages", json={"text": text, **extra}, headers=headers
    )
    assert r.status_code == 202, r.text
    return r


def until(condition, seconds=3.0):
    """The learning runs in the background of the app's loop: wait for what it should do."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError("timed out waiting for the background learning")


def quiet(seconds=0.3):
    """Wait long enough for a call that must NOT happen to have happened."""
    time.sleep(seconds)


def terms(user_id):
    return [t["term"] for t in vocab.list_terms(HOME, user_id)]


@pytest.fixture
def pairing(dictation):
    return dictation.client.app.state.vocabulary_pairing


@pytest.fixture
def told(pairing):
    """What the person is told: records `notify(user_id, event)` of the app's pairing (the home
    it is told in must be the dictation's)."""
    seen: list[tuple[str, dict]] = []

    def record(home_id, user_id, event):
        assert home_id == HOME
        seen.append((user_id, event))

    pairing._notify = record
    return seen


def dictate(dictation, stt, who="ana"):
    """A dictation whose final is `DICTATED`; its `transcription` message."""
    dictation.use(stt)
    return _take(dictation, dictation.tokens[who])


def ana_stt(**kw):
    return AppliedStt(final_text=DICTATED, **kw)


# --- C-G14: the same device, no id, the second time it learns ---------------------------------------------


def test_c_g14_a_dictation_and_the_message_it_became_teach_the_second_time(
    dictation, people, candidates, conversation, told
):
    ana = bearer(dictation.tokens["ana"])
    conv = conversation(ana)
    stt = ana_stt(applied=(people.ana_rule, people.house_rule))
    final = dictate(dictation, stt)
    assert final["text"] == DICTATED and final["dictation_id"]  # additive: the id of its dictation
    assert final["applied_replacements"] == [people.ana_rule, people.house_rule]

    send(dictation, ana, conv, EDITED)  # no dictation_id: the same device is enough
    until(lambda: candidates.call_count == 1)
    request = candidates.calls.last.request
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert json.loads(request.content) == {
        "dictated": DICTATED, "edited": EDITED,
        "applied": [{"id": people.ana_rule, "from": "Zq7Origen", "to": "Zq7Destino"},
                    {"id": people.house_rule, "from": "casa", "to": "hogar"}],
    }
    assert TERM not in terms(people.ana) and told == []  # the first time only counts

    dictate(dictation, stt)
    send(dictation, ana, conv, EDITED)
    until(lambda: TERM in terms(people.ana))
    [row] = [t for t in vocab.list_terms(HOME, people.ana) if t["term"] == TERM]
    assert row["source"] == "learned"
    until(lambda: bool(told))
    [(user_id, event)] = told
    assert user_id == people.ana and event == {
        "type": "vocabulary_learned", "learned": [{"kind": "term", "id": row["id"], "term": TERM}],
        "retired": [],
    }
    assert len(pairing_of(dictation)) == 0  # nothing waits any more


def pairing_of(dictation):
    return dictation.client.app.state.vocabulary_pairing.pending


def test_the_send_is_never_delayed_by_a_slow_transcriber(dictation, people, candidates, conversation):
    import asyncio

    import httpx

    ana = bearer(dictation.tokens["ana"])
    conv = conversation(ana)

    async def slow(request):
        await asyncio.sleep(1.0)
        return httpx.Response(200, json={})

    candidates.mock(side_effect=slow)
    dictate(dictation, ana_stt())
    started = time.monotonic()
    send(dictation, ana, conv, EDITED)
    assert time.monotonic() - started < 0.9  # answered 202 while the call was still running
    until(lambda: candidates.call_count == 1, seconds=3.0)


def test_the_message_of_the_v1_chat_pairs_with_the_same_device_too(
    dictation, people, candidates, conversation
):
    conversation(bearer(dictation.tokens["ana"]))
    dictate(dictation, ana_stt())
    r = dictation.client.post(
        "/v1/chat/completions", json={"messages": [{"role": "user", "content": EDITED}]},
        headers=bearer(dictation.tokens["ana"]),
    )
    assert r.status_code == 200, r.text
    until(lambda: candidates.call_count == 1)
    assert json.loads(candidates.calls.last.request.content)["edited"] == EDITED


def test_a_new_conversation_with_a_first_message_pairs_too(dictation, people, candidates, conversation):
    ana = bearer(dictation.tokens["ana"])
    conversation(ana)
    dictate(dictation, ana_stt())
    r = dictation.client.post("/conversations", json={"message": EDITED}, headers=ana)
    assert r.status_code == 201 and r.json()["message_id"]
    until(lambda: candidates.call_count == 1)


async def test_the_ws_stream_send_pairs_with_or_without_the_id(people, candidates):
    told: list = []
    pairing = learning.Pairing(notify=lambda home_id, user_id, event: told.append((user_id, event)))
    stt = AppliedStt(final_text=DICTATED)
    bridge, ws = await _open(stt, people.ana, pairing)
    session = stt.sessions[0]

    async def send_frame(**frame):
        ws.receive = AsyncMock(side_effect=[
            {"type": "websocket.message", "text": json.dumps({"type": "send", "text": EDITED, **frame})},
            {"type": "websocket.disconnect"},
        ])
        await bridge._client_input_loop()

    await session._final()
    await wait_until(lambda: len(ws.of("transcription")) == 1, 2.0)
    first = ws.of("transcription")[0]["dictation_id"]
    await send_frame()  # no id: this very device's latest dictation
    await wait_until(lambda: candidates.call_count == 1, 3.0)
    assert len(pairing.pending) == 0

    await session._final()
    await wait_until(lambda: len(ws.of("transcription")) == 2, 2.0)
    second = ws.of("transcription")[1]["dictation_id"]
    assert second != first
    await send_frame(dictation_id=second)
    await wait_until(lambda: candidates.call_count == 2, 3.0)

    # An id that is not `[A-Za-z0-9_-]{1,64}` is ignored, as if the frame had none: the message
    # is sent and pairs the way it does without an id (this device's latest), never an error.
    for bad in (5, [], "x" * (pd.DICTATION_ID_MAX + 1), "", "a b", "a/b", "é", "a\n"):
        await session._final()
        await wait_until(lambda: len(pairing.pending) == 1, 2.0)
        expected = candidates.call_count + 1
        await send_frame(dictation_id=bad)
        await wait_until(lambda n=expected: candidates.call_count == n, 3.0)
    assert not [e for e in ws.of("error") if e["code"] == "INVALID_MESSAGE"]
    await bridge.close_all()
    await pairing.aclose()


async def test_the_ws_stream_send_is_paired_only_once_openclaw_accepted_it(
    people, candidates, monkeypatch
):
    from fogar_gateway.services.channel import ConversationChannel

    pairing = learning.Pairing()
    stt = AppliedStt(final_text=DICTATED)
    bridge, ws = await _open(stt, people.ana, pairing)
    await stt.sessions[0]._final()
    await wait_until(lambda: len(ws.of("transcription")) == 1, 2.0)
    real = ConversationChannel.send_user_message

    async def refused(self, *args, **kwargs):
        return "orchestrator_unavailable"  # OpenClaw did not take it

    async def send_frame():
        ws.receive = AsyncMock(side_effect=[
            {"type": "websocket.message", "text": json.dumps({"type": "send", "text": EDITED})},
            {"type": "websocket.disconnect"},
        ])
        await bridge._client_input_loop()

    monkeypatch.setattr(ConversationChannel, "send_user_message", refused)
    await send_frame()
    await wait_until(lambda: ws.of("turn_start") or ws.of("error"), 2.0)
    await asyncio.sleep(0.2)
    assert len(pairing.pending) == 1 and candidates.call_count == 0  # still waiting for its message

    monkeypatch.setattr(ConversationChannel, "send_user_message", real)
    await send_frame()  # accepted this time
    await wait_until(lambda: candidates.call_count == 1, 3.0)
    assert len(pairing.pending) == 0
    await bridge.close_all()
    await pairing.aclose()


# --- C-G15 / C-G16: who may be paired --------------------------------------------------------------------------


def test_c_g15_an_id_of_another_person_or_an_expired_one_pairs_nothing(
    dictation, people, candidates, conversation, db_engine, pairing
):
    ana = bearer(dictation.tokens["ana"])
    bea = _device(db_engine, "movil-bea", ["conversations:write"], people.bea)
    bea_conv = conversation(bea)
    ana_id = dictate(dictation, ana_stt())["dictation_id"]

    send(dictation, bea, bea_conv, EDITED, dictation_id=ana_id)  # Bea sends Ana's id
    quiet()
    assert candidates.call_count == 0
    assert len(pairing.pending) == 1  # nothing was taken from Ana

    now = [time.monotonic()]
    pairing.pending.clock = lambda: now[0]
    other = dictate(dictation, ana_stt())["dictation_id"]  # noted with the fake clock
    now[0] += pd.TTL_S + 1  # ten minutes pass
    send(dictation, ana, conversation(ana), EDITED, dictation_id=other)  # expired, with her own id
    send(dictation, ana, conversation(ana), EDITED)  # …and with none
    quiet()
    assert candidates.call_count == 0 and len(pairing.pending) == 0


def test_the_id_pairs_from_another_device_of_the_same_person(
    dictation, people, candidates, conversation, db_engine
):
    ana = bearer(dictation.tokens["ana"])
    laptop = _device(db_engine, "portatil-ana", ["conversations:write"], people.ana)
    dictation_id = dictate(dictation, ana_stt())["dictation_id"]
    send(dictation, laptop, conversation(laptop), EDITED, dictation_id=dictation_id)
    until(lambda: candidates.call_count == 1)
    assert ana  # (the phone dictated, the laptop sent: the id told them apart)


def test_c_g16_another_device_of_the_same_person_without_an_id_pairs_nothing(
    dictation, people, candidates, conversation, db_engine, pairing
):
    laptop = _device(db_engine, "portatil-ana", ["conversations:write"], people.ana)
    dictate(dictation, ana_stt())  # on the phone
    send(dictation, laptop, conversation(laptop), EDITED)  # sent from the laptop, no id
    quiet()
    assert candidates.call_count == 0
    assert len(pairing.pending) == 1  # still waiting for the phone's own message


# --- the false pairings the gateway itself filters ------------------------------------------------------------


def test_nothing_is_called_for_a_message_that_is_the_dictation_or_over_the_limit(
    dictation, people, candidates, conversation, pairing
):
    ana = bearer(dictation.tokens["ana"])
    conv = conversation(ana)
    dictate(dictation, ana_stt())
    send(dictation, ana, conv, DICTATED)  # sent as it was dictated: nothing to learn
    dictate(dictation, ana_stt())
    send(dictation, ana, conv, EDITED + " " + "x" * pd.MAX_BYTES)  # D-V19: the message is too long
    dictate(dictation, AppliedStt(final_text="ñ" * 1025))  # D-V19: the dictation is too long
    send(dictation, ana, conv, EDITED)
    quiet()
    assert candidates.call_count == 0 and len(pairing.pending) == 0  # all three were taken


def test_a_dictation_is_used_once_and_long_takes_are_joined(
    dictation, people, candidates, conversation, pairing
):
    ana = bearer(dictation.tokens["ana"])
    conv = conversation(ana)
    dictation.use(AppliedStt(final_text="primera frase"))
    _take(dictation, dictation.tokens["ana"])
    dictation.use(AppliedStt(final_text="segunda frase"))
    _take(dictation, dictation.tokens["ana"])
    send(dictation, ana, conv, "primera frase corregida segunda frase")
    until(lambda: candidates.call_count == 1)
    assert json.loads(candidates.calls.last.request.content)["dictated"] == "primera frase segunda frase"
    send(dictation, ana, conv, "otro mensaje")  # the dictation was taken: nothing more
    quiet()
    assert candidates.call_count == 1


@pytest.mark.parametrize("failure", [401, 500, 404, "garbage"])
def test_a_failing_transcriber_costs_the_send_nothing_and_learns_nothing(
    dictation, people, candidates, conversation, told, failure
):
    ana = bearer(dictation.tokens["ana"])
    conv = conversation(ana)
    if failure == "garbage":
        candidates.respond(200, content=b"<html>")
    else:
        candidates.answer({"error": "x"}, status=failure)
    dictate(dictation, ana_stt())
    send(dictation, ana, conv, EDITED)
    until(lambda: candidates.call_count == 1)
    quiet()
    assert sorted(terms(people.ana)) == ["Ana2", "Zq7Propio"] and told == []


# --- C-G18: only with fogar and vocabulary support ----------------------------------------------------------------


@pytest.mark.parametrize(
    "stt", [AppliedStt(name="elevenlabs", final_text=DICTATED), AppliedStt(older=True, final_text=DICTATED)],
    ids=["elevenlabs", "older-transcriber"],
)
def test_c_g18_without_vocabulary_support_nothing_is_kept_or_called(
    dictation, people, candidates, conversation, pairing, stt
):
    ana = bearer(dictation.tokens["ana"])
    conv = conversation(ana)
    final = dictate(dictation, stt)
    assert final["text"] == DICTATED and "dictation_id" not in final
    assert len(pairing.pending) == 0
    send(dictation, ana, conv, EDITED)
    quiet()
    assert candidates.call_count == 0


def test_a_household_device_has_no_person_so_nothing_is_kept(
    dictation, people, candidates, conversation, pairing
):
    final = dictate(dictation, ana_stt(), who="house")
    assert final["text"] == DICTATED and "dictation_id" not in final
    assert len(pairing.pending) == 0


# --- a device or a person that is cut leaves nothing waiting ----------------------------------------------------------


@pytest.mark.parametrize(
    "cut", ["retire", "deactivate_device", "rotate_key", "deactivate_user", "delete_user"]
)
def test_cutting_a_device_or_a_person_forgets_their_waiting_dictations(
    dictation, people, pairing, admin_headers, cut
):
    dictate(dictation, ana_stt())
    dictate(dictation, ana_stt(), who="house")  # the household's keeps nothing: no person
    assert len(pairing.pending) == 1
    c = dictation.client
    if cut == "retire":
        r = c.delete("/home/devices/movil-ana", headers=admin_headers)
    elif cut == "deactivate_device":
        r = c.patch("/home/devices/movil-ana", json={"is_active": False}, headers=admin_headers)
    elif cut == "rotate_key":
        r = c.post("/home/devices/movil-ana/rotate-key", headers=admin_headers)
    elif cut == "deactivate_user":
        r = c.patch(f"/home/users/{people.ana}", json={"is_active": False}, headers=admin_headers)
    else:
        r = c.delete(f"/home/users/{people.ana}", headers=admin_headers)
    assert r.status_code in (200, 204), r.text
    assert len(pairing.pending) == 0


# --- C-G19: the corrections endpoint is gone ---------------------------------------------------------------------------


def test_c_g19_the_corrections_route_does_not_exist(dictation, people, candidates):
    r = dictation.client.post(
        "/me/vocabulary/corrections", json={"dictated": DICTATED, "edited": EDITED},
        headers=bearer(dictation.tokens["ana"]),
    )
    # Any POST to a path the app does not have is a 405 here, never a 404: the web's catch-all
    # `GET /{path:path}` matches every path, so the method is what is refused. It is not served.
    assert r.status_code == 405
    assert not any(p.endswith("/corrections") for p in dictation.client.app.openapi()["paths"])
    assert dictation.client.post("/nothing/at/all", json={}).status_code == r.status_code
    assert candidates.call_count == 0


# --- C-G17: the texts live only in memory, a few minutes ------------------------------------------------------------------


def test_c_g17_no_text_reaches_a_log_the_audit_or_the_disk_and_nothing_waits_afterwards(
    dictation, people, candidates, conversation, pairing, db_engine, caplog, tmp_path
):
    caplog.set_level(logging.DEBUG)
    ana = bearer(dictation.tokens["ana"])
    conv = conversation(ana)
    stt = ana_stt()
    for _ in range(2):  # the second time it learns: counters and a term were written
        dictate(dictation, stt)
        assert len(pairing.pending) == 1  # kept: in memory
        send(dictation, ana, conv, EDITED)
        until(lambda: len(pairing.pending) == 0)
    until(lambda: TERM in terms(people.ana))
    # Failures too: a transcriber whose error text carries the sentences.
    candidates.answer({"error": f"{DICTATED} {EDITED} {TOKEN}"}, status=401)
    dictate(dictation, stt)
    send(dictation, ana, conv, EDITED)
    candidates.answer({"error": "x"}, status=500)
    now = [time.monotonic()]
    pairing.pending.clock = lambda: now[0]
    dictate(dictation, stt)  # left waiting: it expires, it is never written anywhere
    now[0] += pd.TTL_S + 1
    send(dictation, ana, conv, EDITED)
    quiet()
    assert len(pairing.pending) == 0

    # Not in a log at DEBUG…
    assert not any(s in caplog.text for s in (DICTATED, EDITED, *CONTEXT, TOKEN)), caplog.text
    # …nor in `audit_events`…
    with Session(db_engine) as s:
        audit = json.dumps([r.model_dump(mode="json") for r in s.exec(select(AuditEventRecord)).all()])
    assert not any(s in audit for s in (DICTATED, EDITED, *CONTEXT))
    # …nor anywhere on disk: every file under the gateway's home and the database's directory
    # (the sqlite file, its journal/WAL). Only the changed words (candidates: counted and stored,
    # D-V9) may be there; never the sentences around them.
    roots = {Path(os.environ["FOGAR_GATEWAY_HOME"]), Path(db_engine.url.database).parent, tmp_path}
    scanned, control = 0, False
    for root in roots:
        for path in root.rglob("*"):
            if path.is_file() and not path.is_symlink():
                data = path.read_bytes()
                scanned += 1
                control = control or TERM.encode() in data  # the learned word IS in the database
                for needle in (DICTATED, EDITED, *CONTEXT):
                    assert needle.encode() not in data, f"{needle!r} found in {path}"
    # The scan does read the database (it finds the learned word, as designed), so a clean
    # result means the sentences are really nowhere.
    assert scanned > 0 and control and TERM in terms(people.ana)


# --- the notice reaches the person's /events (D-V17) ------------------------------------------------------------------


def test_what_is_learned_reaches_the_persons_events(
    dictation, people, candidates, conversation, monkeypatch
):
    from fogar_gateway.services import events as ev

    monkeypatch.setattr(ev, "STREAM_MAX_S", 8.0)
    ana = bearer(dictation.tokens["ana"])
    conv = conversation(ana)
    stt = ana_stt()
    got: list[dict] = []
    with dictation.client.stream("GET", "/events", headers=ana) as stream:
        lines = stream.iter_lines()
        for line in lines:
            if line.startswith("data: ") and json.loads(line[6:])["type"] == "ready":
                break
        for _ in range(2):
            dictate(dictation, stt)
            send(dictation, ana, conv, EDITED)
            until(lambda: candidates.call_count >= 1)
        for line in lines:
            if line.startswith("data: "):
                got.append(json.loads(line[6:]))
                if got[-1]["type"] == "vocabulary_learned":
                    break
    event = got[-1]
    assert event["type"] == "vocabulary_learned" and event["retired"] == []
    [learned] = event["learned"]
    assert learned["kind"] == "term" and learned["term"] == TERM
    assert vocab.list_terms(HOME, people.ana)[-1]["id"] == learned["id"]  # the id «Deshacer» deletes
