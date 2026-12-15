"""Learning from corrections (G2): `services/vocabulary_learning.py` — thresholds (C-G11), undo
and the 60-day block (C-G12), expiry, only-from-fogar (C-G10) and privacy (C-G13)."""

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from fogar_gateway.db import database
from fogar_gateway.db.models import (
    DEFAULT_HOME_ID,
    UserRecord,
    VocabularyCandidateRecord,
    VocabularyReplacementRecord,
    VocabularyTermRecord,
)
from fogar_gateway.services import transcriber_candidates as tc
from fogar_gateway.services import vocabulary as vocab
from fogar_gateway.services import vocabulary_learning as learning

HOME = DEFAULT_HOME_ID
ANA, BEA = "ana", "bea"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
# Unique strings that must never reach a log.
HEARD, TERM = "Zq7Oido", "Zq7Main"
DICTATED, EDITED = "haz un rebase sobre Zq7Oido", "haz un rebase sobre Zq7Main"


@pytest.fixture()
def engine(monkeypatch, tmp_path):
    eng = create_engine(
        f"sqlite:///{tmp_path / 'gateway.db'}", connect_args={"check_same_thread": False},
        hide_parameters=True,
    )
    SQLModel.metadata.create_all(eng)
    monkeypatch.setattr(database, "_engine", eng)
    with Session(eng) as s:
        for uid in (ANA, BEA):
            s.add(UserRecord(id=uid, username=uid, display_name=uid, password_hash="x"))
        s.commit()
    yield eng
    eng.dispose()


def term_candidate(heard=HEARD, term=TERM) -> tc.Candidate:
    return tc.Candidate("vocabulary", heard, term)


def rule_candidate(heard=HEARD, term=TERM) -> tc.Candidate:
    return tc.Candidate("replacement", heard, term)


def teach(
    *candidates, user=ANA, undone=(), sent=(), now=NOW, dictated=None, edited=None
) -> learning.Outcome:
    """By default the texts are the ones the candidates describe: what was heard, what was sent."""
    if dictated is None:
        dictated = " ".join(c.heard for c in candidates)
    if edited is None:
        edited = " ".join(c.term for c in candidates)
    return learning.apply(
        HOME, user, tc.Answer(tuple(candidates), tuple(undone)), list(sent), now, dictated, edited
    )


def rows(engine, model):
    with Session(engine) as s:
        return list(s.exec(select(model).order_by(model.id)).all())


def counter(engine, kind="vocabulary"):
    found = [r for r in rows(engine, VocabularyCandidateRecord) if r.kind == kind]
    return found[0] if found else None


# --- thresholds (C-G11) ----------------------------------------------------------------------------


def test_a_term_is_learned_the_second_time_not_the_first(engine):
    assert teach(term_candidate()) == learning.NOTHING
    assert rows(engine, VocabularyTermRecord) == []
    assert counter(engine).count == 1

    outcome = teach(term_candidate())
    [term] = rows(engine, VocabularyTermRecord)
    assert (term.term, term.source, term.user_id) == (TERM, "learned", ANA)
    assert outcome.terms == ({"id": term.id, "term": TERM},)
    assert outcome.rules == () and outcome.retired == ()
    assert counter(engine) is None  # a learned candidate's row is gone


def test_a_rule_is_learned_the_third_time(engine):
    for _ in range(2):
        assert teach(rule_candidate()) == learning.NOTHING
    assert rows(engine, VocabularyReplacementRecord) == []
    assert counter(engine, "replacement").count == 2

    outcome = teach(rule_candidate())
    [rule] = rows(engine, VocabularyReplacementRecord)
    assert (rule.from_text, rule.to_text, rule.source, rule.user_id) == (HEARD, TERM, "learned", ANA)
    assert outcome.rules == ({"id": rule.id, "from": HEARD, "to": TERM},)
    assert outcome.terms == ()
    # The learned rule is what `start` carries from now on.
    assert [r.from_text for r in vocab.lists_for(HOME, ANA)[1]] == [HEARD]


def test_the_pair_is_counted_case_insensitively_and_per_person_and_kind(engine):
    teach(term_candidate("Mine", "main"))
    teach(term_candidate("mine", "MAIN"))  # the same pair in other case
    assert [t.term for t in rows(engine, VocabularyTermRecord)] == ["MAIN"]

    teach(term_candidate("x", "y"), user=ANA)
    teach(term_candidate("x", "y"), user=BEA)  # another person: own counter
    teach(rule_candidate("x", "y"), user=ANA)  # another kind: own counter
    assert len(rows(engine, VocabularyCandidateRecord)) == 3
    assert [t.term for t in rows(engine, VocabularyTermRecord)] == ["MAIN"]


def test_a_candidate_unrelated_to_the_texts_is_dropped_whatever_the_transcriber_says(engine):
    hostile = [
        term_candidate("password", "Hunter2"),  # neither side is in the texts
        term_candidate(HEARD, "Hunter2"),  # heard is there, the term was never sent
        term_candidate("password", TERM),  # the term is there, nothing was heard like it
        term_candidate("Zq7", TERM),  # a fragment of a word is not the word
        rule_candidate("password", "Hunter2"),
    ]
    for _ in range(4):
        assert teach(*hostile, dictated=DICTATED, edited=EDITED) == learning.NOTHING
    assert rows(engine, VocabularyCandidateRecord) == []
    assert rows(engine, VocabularyTermRecord) == []

    # The honest pair among them still counts, case-insensitively and as whole words.
    honest = term_candidate(HEARD.upper(), TERM.lower())
    assert teach(*hostile, honest, dictated=DICTATED + ".", edited="(" + EDITED + ")") == learning.NOTHING
    assert [(r.heard_key, r.count) for r in rows(engine, VocabularyCandidateRecord)] == [(HEARD.lower(), 1)]
    assert teach(honest, dictated=DICTATED, edited=EDITED).terms


def test_a_pair_twice_in_one_answer_counts_once(engine):
    teach(term_candidate(), term_candidate())
    assert counter(engine).count == 1


def test_counting_is_one_atomic_upsert_and_loses_no_count_under_concurrency(engine):
    c = term_candidate()
    assert learning._count(HOME, ANA, c, NOW) is False  # first time: the row is inserted
    assert learning._count(HOME, ANA, c, NOW) is True  # second: the same row is updated
    [row] = rows(engine, VocabularyCandidateRecord)
    assert row.count == 2

    other = rule_candidate()
    with ThreadPoolExecutor(max_workers=8) as pool:  # no IntegrityError, no lost update
        results = list(pool.map(lambda _: learning._count(HOME, ANA, other, NOW), range(8)))
    assert results.count(True) == 6  # the 3rd to the 8th reach the threshold of 3
    assert counter(engine, "replacement").count == 8
    assert len(rows(engine, VocabularyCandidateRecord)) == 2


def test_a_pair_twice_in_one_answer_does_not_abort_the_correction(engine):
    teach(term_candidate(), term_candidate("Other", "Thing"), term_candidate())
    assert sorted(r.term for r in rows(engine, VocabularyCandidateRecord)) == ["Thing", TERM]
    assert [r.count for r in rows(engine, VocabularyCandidateRecord)] == [1, 1]


def test_a_term_already_known_is_not_counted_and_its_own_use_is_noted(engine):
    own, _ = vocab.add_term(HOME, ANA, TERM)
    house, _ = vocab.add_term(HOME, None, TERM.upper())
    for _ in range(3):
        teach(term_candidate())
    assert rows(engine, VocabularyCandidateRecord) == []
    mine, theirs = rows(engine, VocabularyTermRecord)
    assert (mine.hits, mine.last_used_at) == (3, NOW)
    # The household's row is read-only for one person's corrections.
    assert (theirs.hits, theirs.last_used_at) == (0, None) and own["id"] != house["id"]


def test_a_pair_the_household_has_is_not_counted_and_nothing_of_it_is_touched(engine):
    vocab.add_term(HOME, None, TERM)
    vocab.add_rule(HOME, None, HEARD, TERM)
    for _ in range(3):
        teach(term_candidate(), rule_candidate())
    assert rows(engine, VocabularyCandidateRecord) == []
    [term], [rule] = rows(engine, VocabularyTermRecord), rows(engine, VocabularyReplacementRecord)
    assert (term.hits, term.last_used_at, rule.last_used_at) == (0, None, None)


def test_a_rule_already_known_is_not_counted_and_a_rule_with_another_to_is_left_alone(engine):
    vocab.add_rule(HOME, ANA, HEARD, TERM)
    vocab.add_rule(HOME, None, "otra", "cosa")
    for _ in range(3):
        teach(rule_candidate(), rule_candidate("OTRA", "distinta"))
    assert rows(engine, VocabularyCandidateRecord) == []
    mine, house = rows(engine, VocabularyReplacementRecord)
    assert mine.last_used_at == NOW and house.last_used_at is None  # the household's: read-only
    assert (house.to_text, len(rows(engine, VocabularyReplacementRecord))) == ("cosa", 2)


# --- caps reuse G1's rules ---------------------------------------------------------------------------


def test_a_learned_term_at_the_cap_forgets_the_least_used_learned_one(engine):
    for i in range(vocab.MAX_PER_OWNER):
        vocab.add_term(HOME, ANA, f"w{i}", "learned" if i else "manual")
    teach(term_candidate())
    teach(term_candidate())
    terms = [t.term for t in rows(engine, VocabularyTermRecord)]
    assert len(terms) == vocab.MAX_PER_OWNER and TERM in terms and "w0" in terms and "w1" not in terms


def test_a_learned_term_with_everything_manual_at_the_cap_is_refused_and_keeps_counting(engine):
    for i in range(vocab.MAX_PER_OWNER):
        vocab.add_term(HOME, ANA, f"w{i}")
    teach(term_candidate())
    assert teach(term_candidate()) == learning.NOTHING
    assert len(rows(engine, VocabularyTermRecord)) == vocab.MAX_PER_OWNER
    assert counter(engine).count == 2  # still due: learned as soon as there is room


# --- the counters of a person are bounded (S1) ----------------------------------------------------


def _fill_candidates(engine, n, *, blocked=0, user=ANA):
    """`n` counter rows of `user`: `c0` is the oldest; the first `blocked` ones are blocked."""
    with Session(engine) as s:
        for i in range(n):
            seen = NOW - timedelta(days=n - i)
            s.add(VocabularyCandidateRecord(
                home_id=HOME, user_id=user, kind="vocabulary", heard=f"h{i}", heard_key=f"h{i}",
                term=f"c{i}", term_key=f"c{i}", count=1, first_seen=seen, last_seen=seen,
                blocked_until=NOW + timedelta(days=5) if i < blocked else None,
            ))
        s.commit()


def test_a_person_keeps_at_most_500_counters_and_the_oldest_unblocked_goes_first(engine):
    assert learning.MAX_CANDIDATES == 500
    _fill_candidates(engine, 500, blocked=2)
    _fill_candidates(engine, 3, user=BEA)  # another person's rows are not counted nor touched
    teach(term_candidate())
    mine = [r for r in rows(engine, VocabularyCandidateRecord) if r.user_id == ANA]
    assert len(mine) == 500
    terms = {r.term for r in mine}
    assert TERM in terms
    assert {"c0", "c1"} <= terms  # blocked, however old: kept
    assert "c2" not in terms and "c3" in terms  # the oldest unblocked one made room
    assert len([r for r in rows(engine, VocabularyCandidateRecord) if r.user_id == BEA]) == 3
    teach(rule_candidate())
    teach(rule_candidate())  # a pair already counted needs no room: nothing else is forgotten
    assert len([r for r in rows(engine, VocabularyCandidateRecord) if r.user_id == ANA]) == 500
    assert counter(engine, "replacement").count == 2
    assert "c3" not in {r.term for r in rows(engine, VocabularyCandidateRecord)}  # gone with the 1st
    assert "c4" in {r.term for r in rows(engine, VocabularyCandidateRecord)}


def test_with_every_counter_blocked_at_the_cap_nothing_new_is_counted(engine):
    _fill_candidates(engine, 500, blocked=500)
    assert teach(term_candidate(), term_candidate()) == learning.NOTHING
    assert len(rows(engine, VocabularyCandidateRecord)) == 500
    assert TERM not in {r.term for r in rows(engine, VocabularyCandidateRecord)}


def test_a_correction_makes_at_most_ten_new_counters(engine):
    many = [term_candidate(f"heard{i}", f"word{i}") for i in range(30)]
    teach(*many)
    assert len(rows(engine, VocabularyCandidateRecord)) == 10


# --- undo (C-G12) ------------------------------------------------------------------------------------


def _learned_rule(engine, user=ANA):
    view, _ = vocab.add_rule(HOME, user, HEARD, TERM, "learned")
    return vocab.RuleRef(f"r{view['id']}", view["id"], HEARD, TERM, mine=user is not None)


def test_two_undos_retire_a_learned_rule_and_block_the_pair_for_sixty_days(engine):
    ref = _learned_rule(engine)
    assert teach(undone=[ref.id], sent=[ref]) == learning.NOTHING  # one undo: kept
    assert rows(engine, VocabularyReplacementRecord)[0].undo_count == 1

    outcome = teach(undone=[ref.id], sent=[ref])
    assert outcome.retired == (ref.id,)
    assert rows(engine, VocabularyReplacementRecord) == []
    blocked = counter(engine, "replacement")
    assert blocked.blocked_until == NOW + timedelta(days=60) and blocked.count == 0

    # The same correction, as often as it comes, does not bring the rule back during the block…
    soon = NOW + timedelta(days=59)
    for _ in range(5):
        assert teach(rule_candidate(), now=soon) == learning.NOTHING
    assert rows(engine, VocabularyReplacementRecord) == []
    assert counter(engine, "replacement").count == 0
    # …and counts again once it has run out.
    later = NOW + timedelta(days=61)
    for _ in range(2):
        assert teach(rule_candidate(), now=later) == learning.NOTHING
    assert teach(rule_candidate(), now=later).rules


def test_undos_must_be_in_a_row_a_use_that_stands_starts_the_count_over(engine):
    ref = _learned_rule(engine)
    other, _ = vocab.add_rule(HOME, ANA, "otro", "cosa", "learned")  # not in this correction
    teach(undone=[ref.id], sent=[ref])
    with Session(engine) as s:  # the other rule was undone once too
        s.get(VocabularyReplacementRecord, other["id"]).undo_count = 1
        s.commit()
    # Applied in a later message and left alone (the transcriber reports nothing undone).
    assert teach(sent=[ref]) == learning.NOTHING
    assert [r.undo_count for r in rows(engine, VocabularyReplacementRecord)] == [0, 1]
    # So the next undo is the first of a new row, not the second: the rule stays.
    assert teach(undone=[ref.id], sent=[ref]) == learning.NOTHING
    assert rows(engine, VocabularyReplacementRecord)[0].undo_count == 1
    # Two in a row still retire it.
    assert teach(undone=[ref.id], sent=[ref]).retired == (ref.id,)


def test_a_rule_undone_in_this_very_correction_keeps_its_count(engine):
    ref = _learned_rule(engine)
    teach(undone=[ref.id], sent=[ref])
    teach(undone=[ref.id], sent=[ref, vocab.RuleRef("r999", 999, "a", "b", mine=True)])
    assert rows(engine, VocabularyReplacementRecord) == []  # retired, not reset by being sent


def _delete_as_the_route_does(kind, row_id, now=NOW):
    delete = vocab.delete_term if kind == "vocabulary" else vocab.delete_rule
    assert delete(HOME, ANA, row_id, before_delete=lambda s, r: learning.block_learned(s, r, now))


def test_deleting_a_learned_term_blocks_it_for_sixty_days_whatever_was_heard(engine):
    for _ in range(2):
        teach(term_candidate())
    [term] = rows(engine, VocabularyTermRecord)
    _delete_as_the_route_does("vocabulary", term.id)  # «Deshacer»
    assert rows(engine, VocabularyTermRecord) == []
    [block] = rows(engine, VocabularyCandidateRecord)
    assert (block.kind, block.heard_key, block.term_key) == ("vocabulary", "", TERM.casefold())
    assert block.blocked_until == NOW + timedelta(days=60)

    soon = NOW + timedelta(days=59)
    for _ in range(5):  # the same correction, and the same word heard some other way
        assert teach(term_candidate(), term_candidate("Otro", TERM.upper()), now=soon) == learning.NOTHING
    assert rows(engine, VocabularyTermRecord) == []
    assert teach(term_candidate("Otro", "Distinta"), now=soon) == learning.NOTHING  # another word counts
    assert {r.term_key for r in rows(engine, VocabularyCandidateRecord)} == {TERM.casefold(), "distinta"}

    later = NOW + timedelta(days=61)  # …and it counts again once the block ran out
    assert teach(term_candidate(), now=later) == learning.NOTHING
    assert teach(term_candidate(), now=later).terms


def test_deleting_a_learned_rule_blocks_its_pair_for_sixty_days(engine):
    for _ in range(3):
        teach(rule_candidate())
    [rule] = rows(engine, VocabularyReplacementRecord)
    _delete_as_the_route_does("replacement", rule.id)
    [block] = rows(engine, VocabularyCandidateRecord)
    assert (block.kind, block.heard_key, block.term_key) == ("replacement", HEARD.casefold(), TERM.casefold())
    assert block.blocked_until == NOW + timedelta(days=60)

    soon = NOW + timedelta(days=59)
    for _ in range(5):
        assert teach(rule_candidate(), now=soon) == learning.NOTHING
    assert rows(engine, VocabularyReplacementRecord) == []
    later = NOW + timedelta(days=61)
    for _ in range(2):
        assert teach(rule_candidate(), now=later) == learning.NOTHING
    assert teach(rule_candidate(), now=later).rules


def test_deleting_a_manual_row_blocks_nothing(engine):
    term, _ = vocab.add_term(HOME, ANA, TERM)
    rule, _ = vocab.add_rule(HOME, ANA, HEARD, TERM)
    _delete_as_the_route_does("vocabulary", term["id"])
    _delete_as_the_route_does("replacement", rule["id"])
    assert rows(engine, VocabularyCandidateRecord) == []
    # A learned one that the person typed over is manual by then: still a plain delete.
    learned, _ = vocab.add_term(HOME, ANA, "Word", "learned")
    vocab.add_term(HOME, ANA, "word")
    _delete_as_the_route_does("vocabulary", learned["id"])
    assert rows(engine, VocabularyCandidateRecord) == []


def test_a_block_that_ran_out_is_replaced_not_duplicated_by_another_delete(engine):
    for _ in range(2):
        teach(term_candidate())
    _delete_as_the_route_does("vocabulary", rows(engine, VocabularyTermRecord)[0].id)
    later = NOW + timedelta(days=61)
    for _ in range(2):
        teach(term_candidate(), now=later)
    _delete_as_the_route_does("vocabulary", rows(engine, VocabularyTermRecord)[0].id, later)
    blocks = [r for r in rows(engine, VocabularyCandidateRecord) if r.heard_key == ""]
    assert len(blocks) == 1 and blocks[0].blocked_until == later + timedelta(days=60)


def test_a_manual_rule_is_never_deleted_by_undoing_it(engine):
    view, _ = vocab.add_rule(HOME, ANA, HEARD, TERM)
    ref = vocab.RuleRef(f"r{view['id']}", view["id"], HEARD, TERM, mine=True)
    for _ in range(4):
        assert teach(undone=[ref.id], sent=[ref]).retired == ()
    [rule] = rows(engine, VocabularyReplacementRecord)
    assert rule.source == "manual" and rule.undo_count == 4
    assert rows(engine, VocabularyCandidateRecord) == []  # nothing blocked either


def test_the_households_rule_is_not_retired_by_one_persons_undo(engine):
    ref = _learned_rule(engine, user=None)
    for _ in range(3):
        assert teach(undone=[ref.id], sent=[ref]).retired == ()
    assert rows(engine, VocabularyReplacementRecord)[0].undo_count == 0


def test_only_a_rule_that_was_sent_can_be_undone(engine):
    ref = _learned_rule(engine)
    for _ in range(3):
        teach(undone=[ref.id], sent=[])  # the transcriber named a rule it was not given
        teach(undone=["r999999", "junk"], sent=[ref])
    assert rows(engine, VocabularyReplacementRecord)[0].undo_count == 0


def test_another_persons_rule_is_not_resolved_and_not_touched(engine):
    theirs, _ = vocab.add_rule(HOME, BEA, "a", "b", "learned")
    mine, _ = vocab.add_rule(HOME, ANA, "c", "d", "learned")
    house, _ = vocab.add_rule(HOME, None, "e", "f")
    ids = [f"r{theirs['id']}", f"r{mine['id']}", f"r{house['id']}", "r", "rx", "r1;", " r1", f"r{2**64}"]
    got = vocab.rules_by_ids(HOME, ANA, ids, 10)
    assert [(r.id, r.mine) for r in got] == [(f"r{mine['id']}", True), (f"r{house['id']}", False)]
    assert vocab.rules_by_ids(HOME, ANA, [f"r{mine['id']}"] * 5 + [f"r{house['id']}"], 1)[0].mine
    assert len(vocab.rules_by_ids(HOME, ANA, [f"r{mine['id']}", f"r{house['id']}"], 1)) == 1
    assert vocab.rules_by_ids("elsewhere", ANA, [f"r{mine['id']}"], 10) == []


# --- expiry ---------------------------------------------------------------------------------------------


def test_prune_forgets_what_nobody_uses_but_never_a_manual_row(engine):
    old, recent = NOW - timedelta(days=61), NOW - timedelta(days=59)
    with Session(engine) as s:
        def term(text, source, created, used=None):
            s.add(VocabularyTermRecord(
                home_id=HOME, user_id=ANA, term=text, term_key=text.lower(), source=source,
                created_at=created, last_used_at=used,
            ))

        def rule(text, source, created, used=None):
            s.add(VocabularyReplacementRecord(
                home_id=HOME, user_id=ANA, from_text=text, from_key=text.lower(), to_text="x",
                source=source, created_at=created, last_used_at=used,
            ))

        for add in (term, rule):
            add("manual-old", "manual", old)  # kept: typed by the person
            add("learned-stale", "learned", old)  # never used, created long ago
            add("learned-lapsed", "learned", old, old)  # last used long ago
            add("learned-used", "learned", old, recent)  # created long ago but used lately
            add("learned-new", "learned", recent)
        for heard, seen, blocked in (
            ("stale", old, None), ("fresh", recent, None), ("expired-block", old, old),
            ("blocked", old, NOW + timedelta(days=3)),
        ):
            s.add(VocabularyCandidateRecord(
                home_id=HOME, user_id=ANA, kind="vocabulary", heard=heard, heard_key=heard,
                term="t", term_key="t", count=1, first_seen=seen, last_seen=seen,
                blocked_until=blocked,
            ))
        s.commit()

    assert learning.prune(NOW) == 2 * 2 + 2
    kept = {"manual-old", "learned-used", "learned-new"}
    assert {t.term for t in rows(engine, VocabularyTermRecord)} == kept
    assert {r.from_text for r in rows(engine, VocabularyReplacementRecord)} == kept
    assert {c.heard for c in rows(engine, VocabularyCandidateRecord)} == {"fresh", "blocked"}
    assert learning.prune(NOW) == 0


# --- only from fogar (C-G10) ----------------------------------------------------------------------------


def test_the_last_final_of_a_device_is_remembered_for_thirty_minutes_and_bounded():
    assert learning.FINALS_TTL_S == 30 * 60
    now = [100.0]
    seen = learning.LastFinals(clock=lambda: now[0])
    assert not seen.supported("tv")  # no final yet
    seen.note("tv", True)
    seen.note("phone", False)
    assert seen.supported("tv") and not seen.supported("phone")
    now[0] += learning.FINALS_TTL_S
    assert seen.supported("tv")
    now[0] += 1
    assert not seen.supported("tv")
    seen.note("tv", True)
    seen.note("tv", False)  # the latest final wins: a fallback to ElevenLabs
    assert not seen.supported("tv")
    for i in range(learning.FINALS_MAX + 5):
        seen.note(f"d{i}", True)
    assert len(seen._seen) == learning.FINALS_MAX and not seen.supported("d0")


class FakeCandidates:
    """Stands for `CandidatesClient`: records its calls."""

    def __init__(self, answer=None, unsupported=False):
        self.answer, self.unsupported, self.calls = answer, unsupported, []

    async def fetch(self, dictated, edited, applied):
        self.calls.append((dictated, edited, list(applied)))
        return self.answer


async def run(fake, *, device="dev", user=ANA, dictated=DICTATED, edited=EDITED, ids=()):
    return await learning.correct(device, HOME, user, dictated, edited, ids, candidates=fake)


async def test_nothing_is_sent_or_counted_unless_the_last_final_was_a_fogar_one(engine):
    fake = FakeCandidates(tc.Answer((term_candidate(),), ()))
    for noted in (None, False):  # no recent final / ElevenLabs, a fallback or an old transcriber
        if noted is not None:
            learning.finals.note("dev", noted)
        for _ in range(3):
            assert await run(fake) == learning.NOTHING
    assert fake.calls == [] and rows(engine, VocabularyCandidateRecord) == []

    learning.finals.note("dev", True)
    await run(fake)
    assert len(fake.calls) == 1 and counter(engine).count == 1
    learning.finals.note("dev", False)  # the next dictation fell back to ElevenLabs
    await run(fake)
    assert len(fake.calls) == 1 and counter(engine).count == 1


class SlowCandidates(FakeCandidates):
    """Tracks how many calls are in flight at once."""

    def __init__(self):
        super().__init__(tc.Answer((), ()))
        self.now = self.peak = 0

    async def fetch(self, dictated, edited, applied):
        self.now += 1
        self.peak = max(self.peak, self.now)
        await asyncio.sleep(0.02)
        self.now -= 1
        return self.answer


async def test_a_person_has_one_call_to_the_transcriber_at_a_time_others_run_alongside(engine):
    learning.finals.note("dev", True)
    learning.finals.note("dev2", True)
    mine = SlowCandidates()
    await asyncio.gather(*(run(mine) for _ in range(5)))
    assert mine.peak == 1  # five corrections of one person: one at a time

    both = SlowCandidates()
    await asyncio.gather(run(both), run(both, device="dev2", user=BEA), run(both))
    assert both.peak == 2  # another person is not made to wait
    assert not learning._locks  # nothing is kept for people with no call in flight


async def test_nothing_is_sent_when_the_endpoint_is_known_to_be_off_or_nothing_changed(engine):
    learning.finals.note("dev", True)
    assert await run(FakeCandidates(unsupported=True)) == learning.NOTHING
    fake = FakeCandidates(tc.Answer((term_candidate(),), ()))
    assert await run(fake, edited=DICTATED) == learning.NOTHING
    assert fake.calls == []


async def test_it_sends_the_rules_that_were_applied_and_learns_through_the_whole_path(engine):
    learning.finals.note("dev", True)
    mine, _ = vocab.add_rule(HOME, ANA, "a", "b")
    theirs, _ = vocab.add_rule(HOME, BEA, "c", "d")
    fake = FakeCandidates(tc.Answer((term_candidate(),), ()))
    await run(fake, ids=[f"r{mine['id']}", f"r{theirs['id']}", "r0"])
    assert fake.calls[0][2] == [(f"r{mine['id']}", "a", "b")]  # another person's rule is not sent
    outcome = await run(fake)
    assert [t["term"] for t in outcome.terms] == [TERM]


async def test_a_transcriber_that_fails_or_answers_nothing_learns_nothing(engine):
    learning.finals.note("dev", True)
    assert await run(FakeCandidates(None)) == learning.NOTHING
    assert await run(FakeCandidates(tc.Answer((), ()))) == learning.NOTHING


# --- privacy (C-G13) ---------------------------------------------------------------------------------------


async def test_no_text_reaches_a_log_while_learning_or_failing(engine, caplog, monkeypatch):
    learning.finals.note("dev", True)
    fake = FakeCandidates(tc.Answer((term_candidate(), rule_candidate()), ()))
    with caplog.at_level(logging.DEBUG):
        for _ in range(3):  # learns the term (2nd) and the rule (3rd)
            await run(fake)
        # A failure whose message carries a text is logged by type only.
        def boom(*_a):
            raise RuntimeError(f"{DICTATED} {HEARD} {TERM}")

        monkeypatch.setattr(learning, "apply", boom)
        assert await run(fake) == learning.NOTHING
        monkeypatch.setattr(vocab, "rules_by_ids", boom)
        assert await run(fake) == learning.NOTHING
        learning.prune(NOW)
    assert "RuntimeError" in caplog.text
    assert not any(s in caplog.text for s in (DICTATED, EDITED, HEARD, TERM, "Zq7")), caplog.text
