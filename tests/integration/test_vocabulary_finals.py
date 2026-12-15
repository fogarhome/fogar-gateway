# ruff: noqa: F811 — fixtures are imported from test_vocabulary_session
"""C-G10 (G2): the bridge and the dictation route note, per device, whether the final they just
delivered came from a session that took the vocabulary (fogar-transcriber); a correction only
teaches when it did."""

import pytest

from fogar_gateway.services.vocabulary_learning import finals
from tests.fakes.bridge import wait_until
from tests.integration.test_vocabulary_session import (  # noqa: F401 — fixtures
    AppliedStt,
    _open,
    _take,
    dictation,
    people,
)


@pytest.mark.parametrize(("name", "expected"), [("fogar", True), ("elevenlabs", False)])
async def test_the_bridge_notes_whether_the_final_came_from_a_fogar_session(people, name, expected):
    stt = AppliedStt(name=name)
    bridge, ws = await _open(stt, people.ana)
    assert not finals.supported("dev")  # no final yet
    await stt.sessions[0]._final()
    await wait_until(lambda: ws.of("transcription"), 2.0)
    assert finals.supported("dev") is expected
    await bridge._sender.aclose(1.0)


async def test_an_empty_final_says_nothing_about_the_session(people):
    stt = AppliedStt(final_text="")
    bridge, _ = await _open(stt, people.ana)
    await stt.sessions[0]._final()
    assert not finals.supported("dev")
    await bridge._sender.aclose(1.0)


async def test_the_latest_final_wins_a_session_that_fell_back_to_elevenlabs(people):
    stt = AppliedStt()
    bridge, ws = await _open(stt, people.ana)
    session = stt.sessions[0]
    await session._final()
    await wait_until(lambda: ws.of("transcription"), 2.0)
    assert finals.supported("dev")
    session.vocabulary_supported = False  # the fallback picked ElevenLabs for the next dictation
    await session._final()
    await wait_until(lambda: len(ws.of("transcription")) == 2, 2.0)
    assert not finals.supported("dev")
    await bridge._sender.aclose(1.0)


def test_dictation_notes_it_too(dictation, people):
    dictation.use(AppliedStt())
    _take(dictation, dictation.tokens["ana"])
    assert finals.supported("movil-ana") and not finals.supported("tele")
    dictation.use(AppliedStt(name="elevenlabs"))
    _take(dictation, dictation.tokens["ana"])
    assert not finals.supported("movil-ana")
