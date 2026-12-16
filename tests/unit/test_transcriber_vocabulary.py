"""The vocabulary and the replacement rules in the fogar adapter (JGW 2026-12-15, G1): what `start`
carries, what `ready.config` says back, and the ids `final.applied_replacements` reports. Against
the fake transcriber (`tests/fakes/transcriber_v2.py`), real sockets on 127.0.0.1."""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from fogar_gateway.core.config import Settings
from fogar_gateway.core.logging import pin_websockets_logging
from fogar_gateway.services.reconnection import ConnectionState
from fogar_gateway.services.speech.fallback import FallbackSttProvider
from fogar_gateway.services.speech.fogar import FogarSttProvider
from fogar_gateway.services.speech.off import OffSttProvider
from fogar_gateway.services.speech.ports import Replacement, SttCallbacks, SttParams
from fogar_gateway.services.transcriber_reconnecting import ReconnectingTranscriberClient
from tests.fakes.transcriber_v2 import FakeTranscriberV2
from tests.unit.test_transcriber_v2 import _Running, _until

FRAME = b"\0" * 640  # 20 ms of float32 silence
VOCAB = ("Fogar", "Zq7Termino")
RULES = (Replacement("r3", "Mine", "main"), Replacement("r9", "Zq7Origen", "Zq7Destino"))


def _session(fake, vocabulary=VOCAB, replacements=RULES, **kw) -> ReconnectingTranscriberClient:
    cbs = SttCallbacks(
        on_transcription=AsyncMock(), on_warning=AsyncMock(), on_status=AsyncMock(),
        on_incomplete=AsyncMock(), on_applied=AsyncMock(),
    )
    return ReconnectingTranscriberClient(
        url=fake.url, client_id="c1", callbacks=cbs,
        params=SttParams(
            language="es", vad_threshold=0.3, vocabulary=vocabulary, replacements=replacements
        ),
        **kw,
    )


async def test_start_carries_the_vocabulary_and_the_rules_only_when_there_are_some():
    async with FakeTranscriberV2() as fake:
        async with _Running(_session(fake)):
            full = (await fake.next_conn()).start
        async with _Running(_session(fake, vocabulary=(), replacements=())):
            empty = (await fake.next_conn()).start
        async with _Running(_session(fake, replacements=())):
            only_terms = (await fake.next_conn()).start
    assert full["vocabulary"] == list(VOCAB)
    assert full["replacements"] == [
        {"id": "r3", "from": "Mine", "to": "main"},
        {"id": "r9", "from": "Zq7Origen", "to": "Zq7Destino"},
    ]
    assert "vocabulary" not in empty and "replacements" not in empty
    assert only_terms["vocabulary"] == list(VOCAB) and "replacements" not in only_terms


async def test_the_lists_go_in_every_start_also_after_a_reconnect():
    async with FakeTranscriberV2() as fake, _Running(_session(fake)):
        conn = await fake.next_conn()
        await conn.close(1011)
        conn2 = await fake.next_conn()
    assert conn2.start == conn.start and conn2.start["vocabulary"] == list(VOCAB)


async def test_ready_config_says_whether_the_server_took_them():
    async with FakeTranscriberV2() as fake:
        async with _Running(_session(fake)) as r:
            await fake.next_conn()
            assert r.s.vocabulary_supported is True
            assert (await _supported_after_drop(fake, r)) is True


async def test_ready_config_says_how_many_terms_it_took():
    async with FakeTranscriberV2() as fake, _Running(_session(fake)) as r:
        await fake.next_conn()
        assert r.s.vocabulary_used == len(VOCAB)  # `ready.config.vocabulary_used`
    async with FakeTranscriberV2(config={"language": "es"}) as fake, _Running(_session(fake)) as r:
        await fake.next_conn()
        assert r.s.vocabulary_used == 0  # an older server: nothing known
    async with FakeTranscriberV2(reject_lists=True) as fake, _Running(_session(fake)) as r:
        await fake.next_conn()
        assert r.s.vocabulary_used == 0  # retried without the lists: none taken


async def _supported_after_drop(fake, r) -> bool:
    conn = fake.conns[-1]
    await conn.close(1011)
    await fake.next_conn()
    await _until(lambda: r.s._client._is_ready)
    return r.s.vocabulary_supported


@pytest.mark.parametrize(
    "config", [False, {"language": "es"}, {"vocabulary_used": 2}, {"vocabulary_used": True,
              "replacements_used": 1}, {"vocabulary_used": "2", "replacements_used": 1}, "odd", [1]],
)
async def test_a_ready_without_the_counts_is_not_supported_and_still_works(config):
    """An older server ignores unknown `start` fields and never says: unsupported, not broken."""
    async with FakeTranscriberV2(config=config) as fake, _Running(_session(fake)) as r:
        conn = await fake.next_conn()
        assert r.s.state == ConnectionState.CONNECTED
        assert r.s.vocabulary_supported is False
        await conn.final(1, "hola")
        await _until(lambda: r.cb.on_transcription.await_args_list)


async def test_the_counts_are_zero_ok_when_nothing_was_sent():
    async with FakeTranscriberV2() as fake, _Running(_session(fake, (), ())) as r:
        await fake.next_conn()
        assert r.s.vocabulary_supported is True  # the server knows them, there was just nothing


async def test_invalid_config_with_lists_is_retried_once_without_them_in_the_same_attempt(caplog):
    pin_websockets_logging()  # as main.py does: websockets at DEBUG would dump every frame
    caplog.set_level(logging.DEBUG)
    async with FakeTranscriberV2(reject_lists=True) as fake, _Running(_session(fake)) as r:
        conn = await fake.next_conn()
        assert r.s.state == ConnectionState.CONNECTED
        assert len(fake.starts) == 2  # the rejected one and the retry: no backoff round between
        assert "vocabulary" in fake.starts[0] and "replacements" in fake.starts[0]
        assert "vocabulary" not in conn.start and "replacements" not in conn.start
        assert r.s.vocabulary_supported is False  # for this connection: it took none
        # Ids of the rules that were not sent do not pass.
        await conn.final(1, "hola", applied_replacements=["r3"])
        await _until(lambda: r.transcriptions())
        r.cb.on_applied.assert_not_awaited()
    ours = "\n".join(
        r.getMessage() for r in caplog.records if not r.name.startswith("websockets.server")  # the fake's
    )
    assert "INVALID_CONFIG" in ours and "vocabulary=2 replacements=2" in ours
    assert "Zq7" not in ours  # neither the lists nor the server's message


async def test_the_next_connection_tries_the_lists_again():
    async with FakeTranscriberV2(reject_lists=True) as fake, _Running(_session(fake)) as r:
        conn = await fake.next_conn()
        await conn.close(1011)
        await fake.next_conn()
        await _until(lambda: r.s._client._is_ready)
    assert [bool(s.get("vocabulary")) for s in fake.starts] == [True, False, True, False]


async def test_only_invalid_config_with_lists_is_retried():
    from fogar_gateway.services.transcriber_client import TranscriberHandshakeError

    async with FakeTranscriberV2(token="right") as fake:  # AUTH_FAILED, lists sent
        s = _session(fake, token="wrong")
        with pytest.raises(TranscriberHandshakeError, match="AUTH_FAILED"):
            await s._client.connect(token="wrong", vocabulary=VOCAB, replacements=RULES)
        assert len(fake.starts) == 1
    async with FakeTranscriberV2(handshake={"type": "error", "code": "INVALID_CONFIG"}) as fake:
        s = _session(fake)  # INVALID_CONFIG, but nothing to drop
        with pytest.raises(TranscriberHandshakeError, match="INVALID_CONFIG"):
            await s._client.connect()
        assert len(fake.starts) == 1


async def test_applied_replacements_arrive_before_their_final_and_only_known_ids():
    async with FakeTranscriberV2() as fake, _Running(_session(fake)) as r:
        conn = await fake.next_conn()
        order: list[str] = []
        r.cb.on_applied.side_effect = lambda ids: order.append(f"applied{ids}")
        r.cb.on_transcription.side_effect = lambda t, f: order.append(f"text:{t}:{f}")
        # `bogus` was never sent, `r3` repeats, one is not even text: only `r3` and `r9` pass.
        await conn.final(1, "sobre main", applied_replacements=["r3", "bogus", "r3", 5, "r9"])
        await _until(lambda: len(order) == 2)
        await conn.final(2, "sin cambios")  # no key at all
        await conn.final(3, "otra", applied_replacements=[])
        await conn.final(4, "rara", applied_replacements="r3")  # not a list
        await conn.final(5, "ajena", applied_replacements=["bogus"])
        await _until(lambda: len(order) == 6)
    assert order[0] == "applied('r3', 'r9')" and order[1] == "text:sobre main:True"
    assert order[2:] == ["text:sin cambios:True", "text:otra:True", "text:rara:True", "text:ajena:True"]


async def test_applied_ids_of_one_connection_are_not_valid_on_the_next_one():
    """The sent ids belong to the connection that sent them: a reconnect sends the same lists, so
    the same ids stay valid; a final never carries over the ids of an earlier final."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake)) as r:
        conn = await fake.next_conn()
        await conn.final(1, "uno", applied_replacements=["r3"])
        await conn.final(2, "dos")
        await _until(lambda: len(r.transcriptions()) == 2)
    assert r.cb.on_applied.await_count == 1


async def test_a_session_without_a_callback_for_them_just_delivers_the_text():
    cbs = SttCallbacks(AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock())  # on_applied is None
    async with FakeTranscriberV2() as fake:
        s = ReconnectingTranscriberClient(
            url=fake.url, client_id="c1", callbacks=cbs,
            params=SttParams(language="es", vad_threshold=0.3, replacements=RULES),
        )
        async with _Running(s):
            conn = await fake.next_conn()
            await conn.final(1, "texto", applied_replacements=["r3"])
            await _until(lambda: cbs.on_transcription.await_args_list)


async def test_a_cut_utterance_reports_no_applied_rules():
    """A final withheld because a reconnect lost its head never reports rules: the text that
    would have carried them is not delivered."""
    async with FakeTranscriberV2() as fake, _Running(_session(fake)) as r:
        conn = await fake.next_conn()
        await r.s.send_audio(FRAME)
        await conn.wait_for(lambda c: c.frames == 1)
        await conn.close(1011)
        conn2 = await fake.next_conn()
        await _until(lambda: r.s._client._is_ready)
        await r.s.send_audio(FRAME)  # the tail of the cut utterance
        await conn2.wait_for(lambda c: c.frames == 1)
        await conn2.final(1, "resto", applied_replacements=["r3"])  # without its head: withheld
        await _until(lambda: r.cb.on_warning.await_count)
        r.cb.on_transcription.assert_not_awaited()
    assert r.cb.on_applied.await_count == 0


async def test_the_lists_never_reach_the_logs_only_their_counts(caplog):
    """C-G13: sentinel terms and rules through connect, ready, a drop, a reconnect and a final."""
    pin_websockets_logging()  # as main.py does: websockets at DEBUG would dump every frame
    with caplog.at_level(logging.DEBUG):
        async with FakeTranscriberV2() as fake, _Running(_session(fake)):
            conn = await fake.next_conn()
            await conn.final(1, "Zq7Destino", applied_replacements=["r9"])
            await conn.close(1011)
            conn2 = await fake.next_conn()
            await conn2.final(1, "otra", applied_replacements=["r3"])
    ours = [r for r in caplog.records if not r.name.startswith("websockets.server")]  # the fake's
    assert ours
    text = "\n".join(r.getMessage() for r in ours)
    for secret in ("Zq7Termino", "Zq7Origen", "Zq7Destino", "Mine", "main", "Fogar"):
        assert secret not in text, secret
    assert "vocabulary=2 replacements=2" in text and "vocabulary_used=2 replacements_used=2" in text


# --- the other providers ignore them ---------------------------------------------------------------


def test_fogar_provider_hands_the_params_to_its_session():
    provider = FogarSttProvider(Settings(TRANSCRIBER_TOKEN=SecretStr("")))
    params = SttParams(language="es", vad_threshold=0.0, vocabulary=VOCAB, replacements=RULES)
    session = provider.open_session(
        client=SimpleNamespace(id="c1"), params=params,
        callbacks=SttCallbacks(AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()),
    )
    assert session._vocabulary == VOCAB and session._replacements == RULES
    assert session.vocabulary_supported is False  # until a `ready` says so


async def test_off_and_a_fallback_that_picked_elevenlabs_are_unsupported():
    off = OffSttProvider().open_session(
        client=SimpleNamespace(id="c1"), params=SttParams("es", 0.0, vocabulary=VOCAB, replacements=RULES),
        callbacks=SttCallbacks(AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()),
    )
    assert off.vocabulary_supported is False

    class Down:  # a fogar that is not ready: the session goes to the fallback
        name = "fogar"
        state = None
        capabilities = SimpleNamespace(warmup_s=0.0)

        async def probe(self) -> bool:
            return False

        def open_session(self, **_kw):  # pragma: no cover - never opened
            raise AssertionError

    class Fallback:
        name = "elevenlabs"
        state = None
        capabilities = SimpleNamespace(warmup_s=0.0)
        def __init__(self) -> None:
            self.opened: list[SttParams] = []

        def open_session(self, *, client, params, callbacks):
            self.opened.append(params)
            return OffSttProvider().open_session(client=client, params=params, callbacks=callbacks)

    fallback = Fallback()
    Down.state = Fallback.state = ConnectionState.CONNECTED  # type: ignore[attr-defined]
    provider = FallbackSttProvider(Down(), fallback)  # type: ignore[arg-type]
    session = provider.open_session(
        client=SimpleNamespace(id="c1"),
        params=SttParams("es", 0.0, vocabulary=VOCAB, replacements=RULES),
        callbacks=SttCallbacks(AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()),
    )
    assert session.vocabulary_supported is False  # nothing picked yet
    await session.start()
    assert session.vocabulary_supported is False  # ElevenLabs (here: its stand-in)
    assert fallback.opened[0].vocabulary == VOCAB  # the params just pass through, unused there
