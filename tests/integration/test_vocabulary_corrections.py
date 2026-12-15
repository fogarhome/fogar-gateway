# ruff: noqa: F811 — fixtures are imported from test_ha_control_api
"""`POST /me/vocabulary/corrections` (JGW 2026-12-15, G2): learning from a corrected message,
against a fake transcriber (respx). Only from fogar (C-G10), thresholds (C-G11), undo (C-G12),
authorization, payload limits and privacy (C-G13)."""

import json
import logging

import httpx
import pytest
from pydantic import SecretStr
from sqlmodel import Session, select

from fogar_gateway.core.config import settings
from fogar_gateway.db.models import (
    AuditEventRecord,
    VocabularyCandidateRecord,
    VocabularyReplacementRecord,
)
from fogar_gateway.services import vocabulary as vocab
from fogar_gateway.services import vocabulary_learning as learning
from tests.integration.test_auth import _add_user
from tests.integration.test_ha_control_api import (  # noqa: F401 — fixtures
    _device,
    member,
    owner,
    tv,
)

URL = "http://stt.test:8003/v1/vocabulary/candidates"
ENDPOINT = "/me/vocabulary/corrections"
TOKEN = "Zq7Token"
# Unique strings that must never reach a log, an error or an audit row.
HEARD, TERM = "Zq7Oido", "Zq7Main"
DICTATED, EDITED = f"haz un rebase sobre {HEARD}", f"haz un rebase sobre {TERM}"
EMPTY = {"learned": {"terms": [], "replacements": []}, "retired": []}
HOME = "home"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from fogar_gateway.api import vocabulary_routes

    monkeypatch.setattr(settings, "TRANSCRIBER_WS_URL", "stt.test:8003")
    monkeypatch.setattr(settings, "TRANSCRIBER_TOKEN", SecretStr(TOKEN))
    vocabulary_routes._writes.clear()
    yield
    vocabulary_routes._writes.clear()


@pytest.fixture
def stt(mock_services):
    """The fake transcriber, a route of the suite's respx router: `stt.answer(body, status)` sets
    what it says, `stt.calls` and `stt.call_count` what it was asked."""
    route = mock_services.post(URL)
    route.respond(200, json={"candidates": [], "undone": []})
    route.answer = lambda body, status=200: route.respond(status, json=body)  # type: ignore[attr-defined]
    return route


@pytest.fixture
def fogar():
    """The member's device just heard a fogar final."""
    learning.finals.note("movil-ana", True)


@pytest.fixture
def reader(db_engine):
    return _device(db_engine, "movil-lee", ["conversations:read"], _add_user(db_engine, "lee"))


def vocabulary_candidate(heard=HEARD, term=TERM):
    return {"kind": "vocabulary", "heard": heard, "term": term, "confidence": 0.5}


def replacement_candidate(heard=HEARD, term=TERM):
    return {"kind": "replacement", "heard": heard, "term": term, "confidence": 0.5}


def correct(client, headers, applied=(), dictated=DICTATED, edited=EDITED):
    return client.post(
        ENDPOINT, headers=headers,
        json={"dictated": dictated, "edited": edited, "applied_replacements": list(applied)},
    )


def audit_rows(db_engine):
    with Session(db_engine) as s:
        return list(s.exec(select(AuditEventRecord).where(
            AuditEventRecord.resource_type == "vocabulary")).all())


# --- C-G11: thresholds ---------------------------------------------------------------------------------


def test_a_term_is_learned_the_second_time_and_the_answer_says_so(client, member, stt, fogar, db_engine):
    stt.answer({"candidates": [vocabulary_candidate()], "undone": []})
    first = correct(client, member)
    assert first.status_code == 200 and first.json() == EMPTY
    assert client.get("/me/vocabulary", headers=member).json() == []

    second = correct(client, member)
    assert second.status_code == 200
    [term] = client.get("/me/vocabulary", headers=member).json()
    assert (term["term"], term["source"]) == (TERM, "learned")
    assert second.json() == {
        "learned": {"terms": [{"id": term["id"], "term": TERM}], "replacements": []}, "retired": [],
    }
    # Undoing it is deleting that row through the existing API.
    assert client.delete(f"/me/vocabulary/{term['id']}", headers=member).status_code == 204
    # The audit row says what and how, nothing else.
    learned = [r for r in audit_rows(db_engine) if r.outcome == "learned"]
    assert [(r.action, r.target, r.resource_id, r.effect) for r in learned] == [
        ("self.vocabulary.write", "term", str(term["id"]), "allow")
    ]
    assert stt.call_count == 2


def test_a_rule_is_learned_the_third_time(client, member, stt, fogar):
    stt.answer({"candidates": [replacement_candidate()], "undone": []})
    assert [correct(client, member).json() for _ in range(2)] == [EMPTY, EMPTY]
    third = correct(client, member).json()
    [rule] = client.get("/me/vocabulary/replacements", headers=member).json()
    assert (rule["from"], rule["to"], rule["source"]) == (HEARD, TERM, "learned")
    assert third == {
        "learned": {"terms": [], "replacements": [{"id": rule["id"], "from": HEARD, "to": TERM}]},
        "retired": [],
    }


def test_deshacer_a_learned_term_or_rule_is_not_relearned_from_the_same_corrections(
    client, member, stt, fogar
):
    stt.answer({"candidates": [vocabulary_candidate(), replacement_candidate()], "undone": []})
    for _ in range(3):
        correct(client, member)
    [term] = client.get("/me/vocabulary", headers=member).json()
    [rule] = client.get("/me/vocabulary/replacements", headers=member).json()
    assert client.delete(f"/me/vocabulary/{term['id']}", headers=member).status_code == 204
    assert client.delete(f"/me/vocabulary/replacements/{rule['id']}", headers=member).status_code == 204
    for _ in range(5):  # the same corrections, again and again
        assert correct(client, member).json() == EMPTY
    assert client.get("/me/vocabulary", headers=member).json() == []
    assert client.get("/me/vocabulary/replacements", headers=member).json() == []


def test_deleting_a_manual_row_does_not_block_it(client, member, stt, fogar):
    term = client.post("/me/vocabulary", json={"term": TERM}, headers=member).json()
    assert client.delete(f"/me/vocabulary/{term['id']}", headers=member).status_code == 204
    stt.answer({"candidates": [vocabulary_candidate()], "undone": []})
    correct(client, member)
    assert correct(client, member).json()["learned"]["terms"]


def test_the_request_to_the_transcriber_carries_the_texts_the_token_and_the_own_rules(
    client, member, owner, stt, fogar, db_engine
):
    mine = client.post("/me/vocabulary/replacements", json={"from": "a", "to": "b"}, headers=member).json()
    theirs = client.post("/me/vocabulary/replacements", json={"from": "c", "to": "d"}, headers=owner).json()
    house = client.post(
        "/homes/home/vocabulary/replacements", json={"from": "e", "to": "f"}, headers=owner
    ).json()
    ids = [f"r{mine['id']}", f"r{theirs['id']}", f"r{house['id']}", "r999999", "junk"]
    assert correct(client, member, applied=ids).status_code == 200
    request = stt.calls.last.request
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert json.loads(request.content) == {
        "dictated": DICTATED, "edited": EDITED,
        "applied": [{"id": f"r{mine['id']}", "from": "a", "to": "b"},
                    {"id": f"r{house['id']}", "from": "e", "to": "f"}],  # not the other person's
    }


def test_at_most_ten_rules_are_sent_to_the_transcriber(client, member, stt, fogar):
    ids = [
        f"r{client.post('/me/vocabulary/replacements', json={'from': f'a{i}', 'to': 'b'}, headers=member).json()['id']}"
        for i in range(15)
    ]
    assert correct(client, member, applied=ids).status_code == 200
    assert len(json.loads(stt.calls.last.request.content)["applied"]) == 10


# --- C-G10: only from fogar ------------------------------------------------------------------------------


@pytest.mark.parametrize("noted", [None, False], ids=["no-recent-final", "not-fogar"])
def test_without_a_fogar_final_nothing_is_sent_or_counted(client, member, stt, db_engine, noted):
    if noted is not None:
        learning.finals.note("movil-ana", noted)  # ElevenLabs, a fallback to it, an older transcriber
    stt.answer({"candidates": [vocabulary_candidate()], "undone": []})
    for _ in range(3):
        r = correct(client, member)
        assert r.status_code == 200 and r.json() == EMPTY
    assert stt.call_count == 0
    with Session(db_engine) as s:
        assert s.exec(select(VocabularyCandidateRecord)).all() == []
    assert client.get("/me/vocabulary", headers=member).json() == []


def test_the_fogar_final_of_another_device_does_not_count(client, member, owner, stt):
    learning.finals.note("movil-sito", True)
    assert correct(client, member).json() == EMPTY
    assert stt.call_count == 0


def test_the_next_final_from_elevenlabs_stops_the_learning(client, member, stt, fogar):
    stt.answer({"candidates": [vocabulary_candidate()], "undone": []})
    correct(client, member)
    assert stt.call_count == 1
    learning.finals.note("movil-ana", False)
    correct(client, member)
    assert stt.call_count == 1 and client.get("/me/vocabulary", headers=member).json() == []


def test_an_unchanged_text_is_not_sent(client, member, stt, fogar):
    assert correct(client, member, edited=DICTATED).json() == EMPTY
    assert stt.call_count == 0


def test_a_404_means_unsupported_and_is_not_asked_again(client, member, stt, fogar):
    stt.answer({}, status=404)
    assert [correct(client, member).json() for _ in range(3)] == [EMPTY] * 3
    assert stt.call_count == 1


@pytest.mark.parametrize("failure", [401, 400, 413, 500, "timeout", "connect", "garbage"])
def test_a_failing_transcriber_is_an_empty_answer_not_an_error(client, member, stt, fogar, failure):
    if failure == "timeout":
        stt.mock(side_effect=httpx.ReadTimeout("slow"))
    elif failure == "connect":
        stt.mock(side_effect=httpx.ConnectError("down"))
    elif failure == "garbage":
        stt.respond(200, content=b"<html>")
    else:
        stt.answer({"error": "x"}, status=failure)
    r = correct(client, member)
    assert r.status_code == 200 and r.json() == EMPTY


def test_a_hostile_answer_teaches_nothing_wrong(client, member, stt, fogar):
    stt.answer({"candidates": [
        {"kind": "vocabulary", "heard": "a" * 500, "term": "b", "confidence": 0.5},
        {"kind": "vocabulary", "heard": "a", "term": "b\x00c", "confidence": 0.5},
        {"kind": "bogus", "heard": "a", "term": "b", "confidence": 0.5},
    ], "undone": ["r1" * 100]})
    for _ in range(3):
        assert correct(client, member).json() == EMPTY
    assert client.get("/me/vocabulary", headers=member).json() == []


def test_a_transcriber_that_proposes_words_that_are_not_in_the_texts_teaches_nothing(
    client, member, stt, fogar, db_engine
):
    stt.answer({"candidates": [
        vocabulary_candidate("password", "Hunter2"),
        vocabulary_candidate(HEARD, "Hunter2"),
        replacement_candidate("password", TERM),
    ], "undone": []})
    for _ in range(4):
        assert correct(client, member).json() == EMPTY
    assert stt.call_count == 4
    assert client.get("/me/vocabulary", headers=member).json() == []
    assert client.get("/me/vocabulary/replacements", headers=member).json() == []
    with Session(db_engine) as s:
        assert s.exec(select(VocabularyCandidateRecord)).all() == []


# --- C-G12: undo --------------------------------------------------------------------------------------------


def test_undoing_a_learned_rule_twice_retires_it_and_it_is_not_relearned(client, member, stt, fogar, db_engine):
    rule = vocab.add_rule(HOME, _user_of(db_engine, "movil-ana"), HEARD, TERM, "learned")[0]
    ref = f"r{rule['id']}"
    stt.answer({"candidates": [], "undone": [ref]})
    first = correct(client, member, applied=[ref])
    assert first.json() == EMPTY
    assert len(client.get("/me/vocabulary/replacements", headers=member).json()) == 1

    second = correct(client, member, applied=[ref])
    assert second.json() == {**EMPTY, "retired": [ref]}
    assert client.get("/me/vocabulary/replacements", headers=member).json() == []
    retired = [r for r in audit_rows(db_engine) if r.outcome == "retired"]
    assert [(r.target, r.resource_id) for r in retired] == [("rule", str(rule["id"]))]

    # The same correction three more times does not bring it back.
    stt.answer({"candidates": [replacement_candidate()], "undone": []})
    for _ in range(4):
        assert correct(client, member).json() == EMPTY
    assert client.get("/me/vocabulary/replacements", headers=member).json() == []


def test_a_manual_rule_is_never_deleted_by_being_undone(client, member, stt, fogar):
    rule = client.post(
        "/me/vocabulary/replacements", json={"from": HEARD, "to": TERM}, headers=member
    ).json()
    ref = f"r{rule['id']}"
    stt.answer({"candidates": [], "undone": [ref]})
    for _ in range(4):
        assert correct(client, member, applied=[ref]).json() == EMPTY
    assert [r["source"] for r in client.get("/me/vocabulary/replacements", headers=member).json()] == ["manual"]


def test_a_rule_the_transcriber_names_but_was_not_sent_is_ignored(client, member, owner, stt, fogar, db_engine):
    theirs = vocab.add_rule(HOME, _user_of(db_engine, "movil-sito"), "c", "d", "learned")[0]
    stt.answer({"candidates": [], "undone": [f"r{theirs['id']}"]})
    for _ in range(3):
        assert correct(client, member, applied=[f"r{theirs['id']}"]).json() == EMPTY
    with Session(db_engine) as s:
        assert s.get(VocabularyReplacementRecord, theirs["id"]).undo_count == 0


# --- authorization -----------------------------------------------------------------------------------------------


def test_a_household_device_or_the_machine_has_no_person(client, tv, admin_headers, stt):
    for headers in (tv, admin_headers):
        r = correct(client, headers)
        assert r.status_code == 403 and r.json()["detail"] == {"code": "person_required"}
    assert stt.call_count == 0


def test_the_channel_scope_and_a_credential_are_required(client, reader, stt):
    r = correct(client, reader)
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"
    assert client.post(ENDPOINT, json={"dictated": "a", "edited": "b"}).status_code == 401
    assert stt.call_count == 0


def test_the_corrections_share_the_persons_write_budget(client, member, stt, fogar, monkeypatch):
    from fogar_gateway.api import vocabulary_routes as routes

    now = [1000.0]
    monkeypatch.setattr(routes, "_clock", lambda: now[0])
    for _ in range(routes.WRITES_PER_MINUTE):
        assert correct(client, member).status_code == 200
    r = correct(client, member)
    assert r.status_code == 429 and r.json()["detail"] == {"code": "too_many_writes"}
    assert int(r.headers["retry-after"]) >= 1
    now[0] += 61
    assert correct(client, member).status_code == 200


# --- payload limits ------------------------------------------------------------------------------------------------


def test_the_limits_are_in_bytes_and_a_422_never_echoes_the_text(client, member, stt, fogar):
    ok = "ñ" * 1024  # 2048 bytes: the limit itself is fine
    assert correct(client, member, dictated=ok, edited="ñ" * 1023 + "a").status_code == 200
    secret = "Zq7Secreto" + "ñ" * 1030  # over 2048 bytes
    bad = [
        {"dictated": secret, "edited": "x"},
        {"dictated": "x", "edited": secret},
        {"dictated": "x", "edited": "y", "applied_replacements": [f"r{i}" for i in range(21)]},
        {"dictated": "x", "edited": "y", "applied_replacements": ["r" + "1" * 70]},
        {"dictated": "x", "edited": "y", "applied_replacements": "r1"},
        {"dictated": "x", "edited": "y", "applied_replacements": [1]},
        {"dictated": "x", "edited": "y", "extra": 1},
        {"dictated": "x"}, {"edited": "y"}, {}, {"dictated": None, "edited": "y"},
        {"dictated": 5, "edited": "y"},
    ]
    for body in bad:
        r = client.post(ENDPOINT, json=body, headers=member)
        assert r.status_code == 422, body
        assert "Zq7Secreto" not in r.text
    r = client.post(  # a lone surrogate is not text
        ENDPOINT, content=b'{"dictated": "\\ud800", "edited": "y"}', headers={**member, "content-type": "application/json"}
    )
    assert r.status_code == 422
    assert stt.call_count == 1  # only the valid one got as far as the transcriber


def test_twenty_ids_are_accepted(client, member, stt, fogar):
    assert correct(client, member, applied=[f"r{i}" for i in range(1, 21)]).status_code == 200


# --- privacy (C-G13) -------------------------------------------------------------------------------------------------


def test_no_text_reaches_a_log_or_the_audit_through_the_endpoint(client, member, stt, fogar, db_engine, caplog):
    secrets = (DICTATED, EDITED, HEARD, TERM, TOKEN, "Zq7")
    caplog.set_level(logging.DEBUG)
    rule = vocab.add_rule(HOME, _user_of(db_engine, "movil-ana"), "Zq7Viejo", "Zq7Nuevo", "learned")[0]
    ref = f"r{rule['id']}"
    stt.answer({"candidates": [vocabulary_candidate(), replacement_candidate()], "undone": [ref]})
    for _ in range(3):  # learns a term and a rule, retires nothing yet
        correct(client, member, applied=[ref])
    stt.answer({"error": f"{DICTATED} {TOKEN}"}, status=401)
    correct(client, member)
    stt.mock(side_effect=httpx.ReadTimeout(f"{EDITED} {TOKEN}"))
    correct(client, member)
    client.post(ENDPOINT, json={"dictated": "x" * 3000, "edited": DICTATED}, headers=member)  # 422

    assert client.get("/me/vocabulary", headers=member).json()  # something was learned
    assert not any(s in caplog.text for s in secrets), caplog.text
    audit = json.dumps([r.model_dump(mode="json") for r in _all_audit(db_engine)])
    assert not any(s in audit for s in secrets)


def _all_audit(db_engine):
    with Session(db_engine) as s:
        return list(s.exec(select(AuditEventRecord)).all())


def _user_of(db_engine, device_id: str) -> str:
    from fogar_gateway.db.models import ClientRecord

    with Session(db_engine) as s:
        user_id = s.get(ClientRecord, device_id).user_id
    assert user_id
    return user_id
