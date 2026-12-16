"""What an STT session sends and gets back (JGW 2026-12-15, G1): the lists in `SttParams` for a
personal and a household device on `/ws/stream` and `/speech/dictation` (C-G1), nothing for
ElevenLabs or off (C-G10), `applied_replacements` to the client, and no text in logs or audit
(C-G13)."""

import asyncio
import json
import logging
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import update
from sqlmodel import Session, select

from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import (
    AuditEventRecord,
    VocabularyReplacementRecord,
    VocabularyTermRecord,
)
from fogar_gateway.models.schemas import Client
from fogar_gateway.services import vocabulary as vocab
from fogar_gateway.services import vocabulary_learning as learning
from fogar_gateway.services.scopes import DEFAULT_SCOPES
from tests.fakes.bridge import make_bridge, wait_until
from tests.fakes.speech import FakeTts
from tests.integration.test_auth import _add_user
from tests.integration.test_ha_control_api import _device
from tests.integration.test_voice_http import FakeStt, FakeSttSession

HOME = "home"
# Unique strings that must never reach a log or an audit row.
S_PERSONAL, S_HOUSE, S_OTHER = "Zq7Propio", "Zq7Casa", "Zq7Ajeno"
S_FROM, S_TO = "Zq7Origen", "Zq7Destino"


class AppliedSession(FakeSttSession):
    """A fogar-like session: reports the rules that changed a final just before delivering it."""

    applied: tuple[str, ...] = ()

    async def _final(self):
        if self.applied:
            await self.callbacks.on_applied(self.applied)
        await super()._final()


class AppliedStt(FakeStt):
    def __init__(self, name="fogar", applied=(), older=False, **kw):
        super().__init__(name=name, **kw)
        self.applied = applied
        self.older = older  # an older transcriber: its `ready` does not know the lists

    def open_session(self, *, client, params, callbacks):
        self.params.append(params)
        session = AppliedSession(callbacks, self.answer, self.final_text, **self.session_kw)
        session.applied = self.applied
        session.vocabulary_supported = self.name == "fogar" and not self.older
        self.sessions.append(session)
        return session


@pytest.fixture
def people(db_engine):
    ana = _add_user(db_engine, "ana")
    bea = _add_user(db_engine, "bea")
    vocab.add_term(HOME, ana, S_PERSONAL)
    vocab.add_term(HOME, ana, "Ana2")
    vocab.add_term(HOME, bea, S_OTHER)
    vocab.add_term(HOME, None, S_HOUSE)
    ana_rule = vocab.add_rule(HOME, ana, S_FROM, S_TO)[0]
    house_rule = vocab.add_rule(HOME, None, "casa", "hogar")[0]
    vocab.add_rule(HOME, bea, "ajena", S_OTHER)
    return SimpleNamespace(
        ana=ana, bea=bea, ana_rule=f"r{ana_rule['id']}", house_rule=f"r{house_rule['id']}",
    )


def _client(user_id: str | None) -> Client:
    return Client(
        id="dev", key_hash="k", is_active=True, scopes=DEFAULT_SCOPES, user_id=user_id, home_id=HOME
    )


async def _open(stt, user_id, pairing=None):
    bridge, ws = make_bridge(
        client=_client(user_id), input_mode="audio", stt=stt, pairing=pairing
    )
    await bridge.connect_internal_services()
    return bridge, ws


# --- /ws/stream: what start carries (C-G1) --------------------------------------------------------


async def test_a_personal_device_sends_its_person_and_the_household(people):
    stt = AppliedStt()
    bridge, _ = await _open(stt, people.ana)
    params = stt.params[0]
    assert params.vocabulary == ("Ana2", S_PERSONAL, S_HOUSE)  # the person first, newest first
    assert [(r.id, r.from_text, r.to_text) for r in params.replacements] == [
        (people.ana_rule, S_FROM, S_TO), (people.house_rule, "casa", "hogar"),
    ]
    await bridge._sender.aclose(1.0)


async def test_a_household_device_sends_only_the_household(people):
    stt = AppliedStt()
    bridge, _ = await _open(stt, None)
    params = stt.params[0]
    assert params.vocabulary == (S_HOUSE,)
    assert [r.id for r in params.replacements] == [people.house_rule]
    await bridge._sender.aclose(1.0)


@pytest.mark.parametrize("name", ["elevenlabs", "off", "fake"])
async def test_only_fogar_gets_them_and_nothing_is_even_read_for_the_others(people, monkeypatch, name):
    """C-G10: ElevenLabs and off ignore them, so the session does not even read the DB."""
    def boom(*_args):
        raise AssertionError("the vocabulary was read for a provider that ignores it")

    monkeypatch.setattr(vocab, "lists_for", boom)
    stt = AppliedStt(name=name)
    bridge, _ = await _open(stt, people.ana)
    assert stt.params[0].vocabulary == () and stt.params[0].replacements == ()
    await bridge._sender.aclose(1.0)


async def test_a_failing_read_opens_the_session_without_the_lists(people, monkeypatch, caplog):
    def boom(*_args):
        raise RuntimeError(S_PERSONAL)  # an error whose text carries a term

    monkeypatch.setattr(vocab, "lists_for", boom)
    stt = AppliedStt()
    with caplog.at_level(logging.DEBUG):
        bridge, _ = await _open(stt, people.ana)
    assert stt.params[0].vocabulary == ()
    assert "RuntimeError" in caplog.text and S_PERSONAL not in caplog.text
    await bridge._sender.aclose(1.0)


# --- /ws/stream: applied_replacements to the client ---------------------------------------------------


async def test_applied_replacements_reach_the_client_only_when_present_and_bump_their_use(people):
    stt = AppliedStt(applied=(people.ana_rule,))
    bridge, ws = await _open(stt, people.ana)
    session = stt.sessions[0]
    await session.callbacks.on_transcription("parcial", False)
    await session._final()  # on_applied first, then the final
    await wait_until(lambda: ws.of("transcription"), 2.0)
    assert ws.of("transcription_partial") == [{"type": "transcription_partial", "text": "parcial"}]
    assert ws.of("transcription") == [
        {"type": "transcription", "text": "hola", "applied_replacements": [people.ana_rule]}
    ]
    # Only the next final's: nothing carries over, and a final without rules has no key.
    session.applied = ()
    await session._final()
    await wait_until(lambda: len(ws.of("transcription")) == 2, 2.0)
    assert ws.of("transcription")[1] == {"type": "transcription", "text": "hola"}
    # The rule it reported is marked used, the household's is not.
    await _until_used(people.ana_rule)
    assert _last_used(people.house_rule) is None
    await bridge._sender.aclose(1.0)


async def test_an_empty_final_drops_the_applied_ids_instead_of_leaking_them(people):
    stt = AppliedStt(applied=(people.ana_rule,), final_text="")
    bridge, ws = await _open(stt, people.ana)
    session = stt.sessions[0]
    await session._final()  # an empty final: nothing to show, nothing to attach
    session.final_text, session.applied = "siguiente", ()
    await session._final()
    await wait_until(lambda: ws.of("transcription"), 2.0)
    assert ws.of("transcription") == [{"type": "transcription", "text": "siguiente"}]
    await bridge._sender.aclose(1.0)


def _learned_terms(people):
    """Two learned terms of Ana's, both created 61 days ago (so due to expire): `Zq7Vieja` is
    older than `Zq7Nueva`, which is therefore sent first among the learned ones."""
    ids = [vocab.add_term(HOME, people.ana, t, "learned")[0]["id"] for t in ("Zq7Vieja", "Zq7Nueva")]
    with Session(get_engine()) as s:
        s.exec(update(VocabularyTermRecord).values(created_at=datetime.now(UTC) - timedelta(days=61)))
        s.commit()
    return ids


def _term_used(term_id: int):
    with Session(get_engine()) as s:
        return s.get(VocabularyTermRecord, term_id).last_used_at


async def test_a_learned_term_that_shows_up_in_a_final_is_used_and_survives_the_expiry(people):
    old, new = _learned_terms(people)
    stt = AppliedStt(final_text="dime zq7NUEVA ahora")  # `Zq7Vieja` is sent in `start`, never said
    bridge, _ = await _open(stt, people.ana)
    assert {"Zq7Vieja", "Zq7Nueva"} <= set(stt.params[0].vocabulary)
    await asyncio.sleep(0.2)  # being sent is not being used: nothing is marked at the start
    assert _term_used(new) is None and _term_used(old) is None
    await stt.sessions[0]._final()
    async with asyncio.timeout(3):
        while _term_used(new) is None:
            await asyncio.sleep(0.02)
    assert _term_used(old) is None
    assert learning.prune(datetime.now(UTC)) == 1  # `Zq7Vieja` expires, the said one does not
    with Session(get_engine()) as s:
        assert s.get(VocabularyTermRecord, new) is not None and s.get(VocabularyTermRecord, old) is None
    await bridge._sender.aclose(1.0)


@pytest.mark.parametrize("stt", [AppliedStt(older=True), AppliedStt(name="elevenlabs")],
                         ids=["older-transcriber", "elevenlabs"])
async def test_without_vocabulary_support_no_term_is_marked_used(people, stt):
    _, new = _learned_terms(people)
    stt.final_text = "dime Zq7Nueva ahora"
    bridge, _ = await _open(stt, people.ana)
    await stt.sessions[0]._final()
    await asyncio.sleep(0.2)  # the bookkeeping would run in the background
    assert _term_used(new) is None
    await bridge._sender.aclose(1.0)


def _last_used(rule_id: str):
    with Session(get_engine()) as s:
        return s.get(VocabularyReplacementRecord, int(rule_id[1:])).last_used_at


async def _until_used(rule_id: str) -> None:
    async with asyncio.timeout(3):
        while _last_used(rule_id) is None:
            await asyncio.sleep(0.02)


# --- /speech/dictation -----------------------------------------------------------------------------------


@pytest.fixture
def dictation(client, db_engine, people, monkeypatch):
    from fogar_gateway.api import dictation_routes
    from fogar_gateway.core.config import settings
    from fogar_gateway.services import events as ev

    monkeypatch.setattr(settings, "AUDIO_PACING_ENABLED", False)
    monkeypatch.setattr(ev, "STREAM_MAX_S", 1.5)
    ana = _device(db_engine, "movil-ana", ["conversations:write"], people.ana)
    house = _device(db_engine, "tele", ["conversations:write"])
    tokens = {"ana": ana["authorization"].split()[1], "house": house["authorization"].split()[1]}

    def use(stt):
        client.app.state.speech = SimpleNamespace(stt=stt, tts=FakeTts())
        return stt

    return SimpleNamespace(client=client, tokens=tokens, use=use, routes=dictation_routes)


def _take(dictation, token):
    with dictation.client.websocket_connect("/speech/dictation") as ws:
        ws.send_json({"protocol": 5, "token": token})
        ws.send_bytes(b"\x00" * 64)
        assert ws.receive_json()["type"] == "transcription_partial"
        ws.send_json({"type": "end"})
        return ws.receive_json()


def test_dictation_sends_the_lists_of_the_device(dictation, people):
    stt = dictation.use(AppliedStt())
    _take(dictation, dictation.tokens["ana"])
    _take(dictation, dictation.tokens["house"])
    personal, household = stt.params
    assert personal.vocabulary == ("Ana2", S_PERSONAL, S_HOUSE)
    assert [r.id for r in personal.replacements] == [people.ana_rule, people.house_rule]
    assert household.vocabulary == (S_HOUSE,)
    assert [r.id for r in household.replacements] == [people.house_rule]


def test_dictation_with_elevenlabs_sends_nothing(dictation, people):
    # (`off` closes the dictation before a session exists, so it has nothing to send either.)
    stt = dictation.use(AppliedStt(name="elevenlabs"))
    _take(dictation, dictation.tokens["ana"])
    assert stt.params[0].vocabulary == () and stt.params[0].replacements == ()


def test_dictation_delivers_applied_replacements_and_bumps_their_use(dictation, people):
    dictation.use(AppliedStt(applied=(people.ana_rule,)))
    message = _take(dictation, dictation.tokens["ana"])
    assert isinstance(message.pop("dictation_id"), str)  # additive; its value is random
    assert message == {
        "type": "transcription", "text": "hola", "applied_replacements": [people.ana_rule],
    }
    for _ in range(100):  # the bump runs in the background
        if _last_used(people.ana_rule) is not None:
            break
        time.sleep(0.02)
    assert _last_used(people.ana_rule) is not None
    assert _last_used(people.house_rule) is None
    # And a final with nothing applied has no key.
    dictation.use(AppliedStt())
    message = _take(dictation, dictation.tokens["ana"])
    assert isinstance(message.pop("dictation_id"), str)
    assert message == {"type": "transcription", "text": "hola"}


def test_dictation_marks_the_terms_that_show_up_in_the_final_as_used(dictation, people):
    old, new = _learned_terms(people)
    dictation.use(AppliedStt(final_text="dime Zq7Nueva"))
    _take(dictation, dictation.tokens["ana"])
    for _ in range(100):  # the bump runs in the background
        if _term_used(new) is not None:
            break
        time.sleep(0.02)
    assert _term_used(new) is not None and _term_used(old) is None


# --- privacy -------------------------------------------------------------------------------------------


async def test_the_final_text_is_not_logged(people, caplog):
    stt = AppliedStt(final_text=f"dime {S_TO} ahora")
    with caplog.at_level(logging.DEBUG):
        bridge, ws = await _open(stt, people.ana)
        await stt.sessions[0]._final()
        await wait_until(lambda: ws.of("transcription"), 2.0)
        await bridge._sender.aclose(1.0)
    assert ws.of("transcription")[0]["text"] == f"dime {S_TO} ahora"
    assert S_TO not in caplog.text and "dime" not in caplog.text


async def test_no_text_reaches_a_log_or_the_audit_through_a_session(people, db_engine, caplog):
    secrets = (S_PERSONAL, S_HOUSE, S_OTHER, S_FROM, S_TO)
    stt = AppliedStt(applied=(people.ana_rule,))
    with caplog.at_level(logging.DEBUG):
        bridge, ws = await _open(stt, people.ana)
        await stt.sessions[0]._final()
        await wait_until(lambda: ws.of("transcription"), 2.0)
        await _until_used(people.ana_rule)
        await bridge._sender.aclose(1.0)
    assert not any(s in caplog.text for s in secrets)
    with Session(db_engine) as s:
        audit = json.dumps([r.model_dump(mode="json") for r in s.exec(select(AuditEventRecord)).all()])
    assert not any(s in audit for s in secrets)
