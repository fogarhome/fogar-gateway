"""Vocabulary learning against the transcriber's clean text (fogar-transcriber >= 5.3.0): the
`final` carries `text` (what the person saw, after the deterministic Spanish rules) and
`raw_text` (Whisper's words); only the person's own corrections may teach anything, never the
rules' edits («tres punto cuatro» -> «3.4»). The chain is real from the socket to the learning
(fake transcriber -> `TranscriberClient` -> `FogarBridge._on_transcription` -> `Pairing` -> `learn`);
only the candidates endpoint is faked, by a word diff as the real one does it."""

import difflib
from types import SimpleNamespace

import pytest

from fogar_gateway.models.schemas import Client
from fogar_gateway.services import transcriber_candidates as tc
from fogar_gateway.services import vocabulary as vocab
from fogar_gateway.services.scopes import DEFAULT_SCOPES
from fogar_gateway.services.vocabulary_learning import Pairing
from tests.fakes.bridge import make_bridge, wait_until
from tests.fakes.transcriber_v2 import FakeTranscriberV2
from tests.unit.test_transcriber_v2 import _Running, _until
from tests.unit.test_transcriber_vocabulary import _session
from tests.unit.test_vocabulary_learning import ANA, HOME, engine  # noqa: F401 — fixture

pytestmark = pytest.mark.usefixtures("engine")

HEARD, TERM = "Zq7Oido", "Zq7Main"
RAW = f"actualiza a la versión tres punto cuatro con {HEARD}"
CLEAN = f"Actualiza a la versión 3.4 con {HEARD}"  # what the rules made of it, what the person saw
EXTRA = {"raw_text": RAW, "edits": [{"kind": "number"}, {"kind": "version"}],
         "uncertain": [{"start": 31, "end": 38, "p": 0.41, "suggestion": TERM}]}


class DiffCandidates:
    """The transcriber's `POST /v1/vocabulary/candidates`, reduced to a word diff."""

    unsupported = False

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def fetch(self, dictated, edited, applied):
        self.calls.append((dictated, edited))
        a, b = dictated.split(), edited.split()
        found = []
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b).get_opcodes():
            if op == "replace":
                heard, term = " ".join(a[i1:i2]), " ".join(b[j1:j2])
                found.append(tc.Candidate("replacement", heard, term))
                if i2 - i1 == j2 - j1 == 1:
                    found.append(tc.Candidate("vocabulary", heard, term))
        return tc.Answer(tuple(found), ())


class Dictating:
    """Dictates through the real client and the real bridge (`_on_transcription`, which hands the
    final's text to `note_final` and to the person), then sends what the person types."""

    def __init__(self, fake: FakeTranscriberV2, running: _Running) -> None:
        self.fake, self.running, self.utterance = fake, running, 0
        self.candidates = DiffCandidates()
        self.pairing = Pairing(candidates=self.candidates)  # type: ignore[arg-type]
        self.client = Client(
            id="movil-ana", key_hash="k", is_active=True, scopes=DEFAULT_SCOPES,
            user_id=ANA, home_id=HOME,
        )
        self.bridge, self.ws = make_bridge(
            client=self.client, transcriber=SimpleNamespace(vocabulary_supported=True),
            pairing=self.pairing,
        )
        running.cb.on_transcription.side_effect = self.bridge._on_transcription

    async def dictate(self, sends: str) -> None:
        self.utterance += 1
        if self.utterance == 1:
            self.conn = await self.fake.next_conn()
        await self.conn.final(self.utterance, CLEAN, **EXTRA)
        await wait_until(lambda: len(self.ws.of("transcription")) == self.utterance, 3.0)
        shown = self.ws.of("transcription")[-1]
        assert shown["text"] == CLEAN  # what the person sees
        self.pairing.message_sent(self.client, sends, shown.get("dictation_id"))
        await _until(lambda: not self.pairing._tasks)

    async def aclose(self) -> None:
        await self.bridge._sender.aclose(1.0)


async def test_the_final_with_the_new_fields_is_delivered_as_its_clean_text():
    async with FakeTranscriberV2() as fake, _Running(_session(fake, (), ())) as r:
        conn = await fake.next_conn()
        await conn.final(1, CLEAN, **EXTRA)
        await _until(lambda: r.transcriptions())
    assert r.transcriptions() == [(CLEAN, True)]  # not raw_text, and the frame was not dropped


async def test_sent_unchanged_nothing_is_learned_the_rules_edits_are_not_corrections():
    async with FakeTranscriberV2() as fake, _Running(_session(fake, (), ())) as r:
        d = Dictating(fake, r)
        for _ in range(3):  # more often than any threshold
            await d.dictate(CLEAN)
        await d.aclose()
    assert d.candidates.calls == []  # the transcriber is not even asked
    assert vocab.list_terms(HOME, ANA) == [] and vocab.list_rules(HOME, ANA) == []


async def test_one_misheard_term_fixed_is_all_that_is_learned():
    fixed = CLEAN.replace(HEARD, TERM)
    async with FakeTranscriberV2() as fake, _Running(_session(fake, (), ())) as r:
        d = Dictating(fake, r)
        for _ in range(3):
            await d.dictate(fixed)
        await d.aclose()
    # The pair the transcriber is asked about is the clean text the person saw, never the raw one.
    assert d.candidates.calls == [(CLEAN, fixed)] * 3
    assert [t["term"] for t in vocab.list_terms(HOME, ANA)] == [TERM]
    assert [(x["from"], x["to"]) for x in vocab.list_rules(HOME, ANA)] == [(HEARD, TERM)]

