"""fogar-transcriber's candidates endpoint (G2): `services/transcriber_candidates.py`, against a
fake transcriber (respx). Strict answer validation, the 404 «unsupported» memory, every failure
as `None`, and nothing of the texts or the token in any log (C-G13)."""

import json
import logging

import httpx
import pytest
import respx
from pydantic import SecretStr

from fogar_gateway.core.config import settings
from fogar_gateway.services import transcriber_candidates as tc

URL = "http://stt.test:8003/v1/vocabulary/candidates"
TOKEN = "Zq7Token"
DICTATED, EDITED = "haz un rebase sobre Zq7Oido", "haz un rebase sobre Zq7Main"
HEARD, TERM = "Zq7Oido", "Zq7Main"


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "TRANSCRIBER_WS_URL", "stt.test:8003")
    monkeypatch.setattr(settings, "TRANSCRIBER_TOKEN", SecretStr(TOKEN))


def good(**extra) -> dict:
    return {
        "candidates": [{"kind": "vocabulary", "heard": HEARD, "term": TERM, "confidence": 0.5}],
        "undone": [], **extra,
    }


# --- the request -----------------------------------------------------------------------------------


async def test_it_posts_the_texts_and_the_applied_rules_with_the_bearer_token():
    with respx.mock:
        route = respx.post(URL).respond(200, json=good(undone=["r1"]))
        answer = await tc.CandidatesClient().fetch(DICTATED, EDITED, [("r1", "mina", "main")])
    request = route.calls.last.request
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert json.loads(request.content) == {
        "dictated": DICTATED, "edited": EDITED,
        "applied": [{"id": "r1", "from": "mina", "to": "main"}],
    }
    assert answer == tc.Answer((tc.Candidate("vocabulary", HEARD, TERM),), ("r1",))


async def test_one_shared_client_that_ignores_the_environment_is_closed_by_aclose(monkeypatch):
    # A proxy in the environment must never get the texts or the bearer token.
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.test:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.test:3128")
    client = tc.CandidatesClient()
    assert client._http is None  # created lazily
    with respx.mock:
        respx.post(URL).respond(200, json=good())
        await client.fetch(DICTATED, EDITED, [])
        shared = client._http
        await client.fetch(DICTATED, EDITED, [])
    assert shared is not None and client._http is shared  # not one per call
    assert shared.trust_env is False
    await client.aclose()
    assert shared.is_closed and client._http is None
    await client.aclose()  # idempotent
    with respx.mock:  # and it is made again if it is used after
        respx.post(URL).respond(200, json=good())
        assert await client.fetch(DICTATED, EDITED, []) is not None
    assert client._http is not None and client._http is not shared
    await client.aclose()


async def test_without_a_token_no_authorization_header_is_sent(monkeypatch):
    monkeypatch.setattr(settings, "TRANSCRIBER_TOKEN", SecretStr(""))
    with respx.mock:
        route = respx.post(URL).respond(200, json=good())
        await tc.CandidatesClient().fetch(DICTATED, EDITED, [])
    assert "authorization" not in route.calls.last.request.headers


async def test_at_most_ten_rules_are_sent():
    rules = [(f"r{i}", f"a{i}", f"b{i}") for i in range(15)]
    with respx.mock:
        route = respx.post(URL).respond(200, json=good())
        await tc.CandidatesClient().fetch(DICTATED, EDITED, rules)
    assert len(json.loads(route.calls.last.request.content)["applied"]) == 10


# --- the answer is validated -----------------------------------------------------------------------


def _answer(candidates, undone=()):
    return tc.parse(json.dumps({"candidates": candidates, "undone": list(undone)}).encode())


def test_malformed_candidates_are_dropped_and_unknown_fields_ignored():
    ok = {"kind": "replacement", "heard": "Zq7Oido", "term": "Zq7Main", "confidence": 1, "x": 1}
    answer = _answer([
        ok,
        {"kind": "other", "heard": "a", "term": "b", "confidence": 0.5},  # unknown kind
        {"kind": "vocabulary", "heard": "a" * 41, "term": "b", "confidence": 0.5},  # too long
        {"kind": "vocabulary", "heard": "a", "term": "", "confidence": 0.5},  # empty
        {"kind": "vocabulary", "heard": "a\x00", "term": "b", "confidence": 0.5},  # control
        {"kind": "vocabulary", "heard": "Main", "term": "main", "confidence": 0.5},  # same word
        {"kind": "vocabulary", "heard": 1, "term": "b", "confidence": 0.5},
        "text", 5, None,
    ])
    assert answer is not None
    assert answer.candidates == (tc.Candidate("replacement", "Zq7Oido", "Zq7Main"),)


@pytest.mark.parametrize("extra", [{}, {"confidence": 1.5}, {"confidence": True},
                                   {"confidence": "high"}, {"confidence": None}])
def test_the_confidence_is_ignored_so_a_missing_or_odd_one_drops_nothing(extra):
    # It is sound similarity, not Whisper's confidence: no reason to refuse a candidate for it.
    answer = _answer([{"kind": "vocabulary", "heard": "a", "term": "b", **extra}])
    assert answer.candidates == (tc.Candidate("vocabulary", "a", "b"),)


def test_a_candidate_is_at_most_three_words_on_each_side():
    """A hostile transcriber cannot teach a sentence as a «word» (the texts are in what was
    dictated and sent, so the other checks would let it through)."""
    three, four = "uno dos tres", "uno dos tres cuatro"
    answer = _answer([
        {"kind": "replacement", "heard": three, "term": "a b c"},  # the limit itself fits
        {"kind": "replacement", "heard": four, "term": "x"},
        {"kind": "replacement", "heard": "x", "term": four},
        {"kind": "vocabulary", "heard": four, "term": four.upper()},
    ])
    assert answer.candidates == (tc.Candidate("replacement", "uno dos tres", "a b c"),)


def test_a_rule_text_may_be_longer_than_a_term():
    long = "x" * 50  # over a term's 40 bytes, under a rule's 60
    assert _answer([{"kind": "replacement", "heard": long, "term": "b", "confidence": 0.5}]).candidates
    assert not _answer([{"kind": "vocabulary", "heard": long, "term": "b", "confidence": 0.5}]).candidates


def test_at_most_ten_candidates_and_undone_ids_are_bounded():
    many = [{"kind": "vocabulary", "heard": f"a{i}", "term": f"b{i}", "confidence": 0.5} for i in range(30)]
    answer = _answer(many, undone=[f"r{i}" for i in range(30)])
    assert len(answer.candidates) == 10 and len(answer.undone) == 10
    answer = _answer([], undone=["r1", 5, None, "", "x" * 65])
    assert answer.undone == ("r1",)


@pytest.mark.parametrize("body", [b"", b"nope", b"[]", b'"x"', b"null", b"\xff\xfe"])
def test_an_answer_that_is_not_an_object_is_none(body):
    assert tc.parse(body) is None


def test_a_hostile_deeply_nested_body_is_none_not_an_error(monkeypatch):
    # Deeper than the parser's recursion allows (where that limit sits depends on the Python:
    # the 64 KiB cap keeps a real body under it today, but `parse` does not rely on that).
    assert tc.parse(b"[" * 400_000 + b"]" * 400_000) is None

    def too_deep(_body):
        raise RecursionError

    monkeypatch.setattr(tc.json, "loads", too_deep)
    assert tc.parse(b"[[[]]]") is None


def test_a_wrong_shape_inside_the_object_gives_empty_lists():
    assert tc.parse(b'{"candidates": 5, "undone": "r1"}') == tc.Answer((), ())
    assert tc.parse(b"{}") == tc.Answer((), ())


# --- failures --------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [400, 401, 413, 429, 500, 503])
async def test_an_error_status_is_none_and_is_not_remembered(status):
    client = tc.CandidatesClient()
    with respx.mock:
        route = respx.post(URL).respond(status, json={"error": "x"})
        assert await client.fetch(DICTATED, EDITED, []) is None
        assert await client.fetch(DICTATED, EDITED, []) is None
    assert route.call_count == 2 and not client.unsupported


async def test_a_404_is_remembered_for_ten_minutes_and_then_asked_again():
    now = [1000.0]
    client = tc.CandidatesClient(clock=lambda: now[0])
    with respx.mock:
        route = respx.post(URL).respond(404)
        assert await client.fetch(DICTATED, EDITED, []) is None
        assert client.unsupported
        assert await client.fetch(DICTATED, EDITED, []) is None
        assert route.call_count == 1  # not asked again
        now[0] += tc.UNSUPPORTED_TTL_S - 1
        assert client.unsupported
        now[0] += 2
        assert not client.unsupported
        route.respond(200, json=good())
        assert await client.fetch(DICTATED, EDITED, []) is not None
    assert route.call_count == 2


async def test_a_timeout_or_a_connection_error_is_none():
    with respx.mock:
        respx.post(URL).mock(side_effect=httpx.ConnectTimeout("slow"))
        assert await tc.CandidatesClient().fetch(DICTATED, EDITED, []) is None
        respx.post(URL).mock(side_effect=httpx.ConnectError("down"))
        assert await tc.CandidatesClient().fetch(DICTATED, EDITED, []) is None


async def test_a_slow_transcriber_is_cut_at_the_overall_timeout(monkeypatch):
    import asyncio

    monkeypatch.setattr(tc, "TIMEOUT_S", 0.05)

    async def slow(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json=good())

    with respx.mock:
        respx.post(URL).mock(side_effect=slow)
        assert await tc.CandidatesClient().fetch(DICTATED, EDITED, []) is None


async def test_an_answer_over_the_cap_is_none():
    huge = {"candidates": [], "undone": [], "pad": "x" * (tc.MAX_RESPONSE_BYTES + 1)}
    with respx.mock:
        respx.post(URL).respond(200, json=huge)
        assert await tc.CandidatesClient().fetch(DICTATED, EDITED, []) is None


async def test_a_body_that_is_not_json_is_none():
    with respx.mock:
        respx.post(URL).respond(200, content=b"<html>")
        assert await tc.CandidatesClient().fetch(DICTATED, EDITED, []) is None


# --- privacy (C-G13) ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, json=good()), httpx.Response(200, content=b"nope"),
        httpx.Response(401, json={"detail": f"{DICTATED} {TOKEN}"}), httpx.Response(404),
        httpx.Response(500, text=f"{EDITED}"), "timeout", "connect",
    ],
    ids=["ok", "not-json", "401", "404", "500", "timeout", "connect"],
)
async def test_neither_the_texts_nor_the_token_reach_a_log_at_debug(reply, caplog):
    secrets = (DICTATED, EDITED, HEARD, TERM, TOKEN, "Zq7")
    with respx.mock, caplog.at_level(logging.DEBUG):
        route = respx.post(URL)
        if reply == "timeout":
            route.mock(side_effect=httpx.ReadTimeout(f"{DICTATED} {TOKEN}"))
        elif reply == "connect":
            route.mock(side_effect=httpx.ConnectError(f"{EDITED} {TOKEN}"))
        else:
            route.mock(return_value=reply)
        await tc.CandidatesClient().fetch(DICTATED, EDITED, [("r1", HEARD, TERM)])
    assert not any(s in caplog.text for s in secrets), caplog.text
