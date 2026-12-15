"""Learning the vocabulary from corrections (JGW 2026-12-15, G2; D-V9..D-V13).

The client reports a message the person edited before sending it (`correct`): what they saw,
what they sent and which of the rules reported applied are in play. The transcriber says which
changes look like a mis-heard word and which rules were undone
(`services/transcriber_candidates.py`); this module only **counts and decides**:

- A `vocabulary` candidate becomes a learned term the 2nd time the same pair is proposed, a
  `replacement` one a learned rule the 3rd (`THRESHOLD`). A pair already known (a term or a rule
  with that `from`, the person's or the household's) is not counted: its use is noted instead.
  Nothing is counted for a pair the person blocked (see below). D-V9's first-time learning of
  a doubtful hearing waits for the transcriber's T3 (a `low_confidence` flag of its own: the
  `confidence` it sends today is sound similarity, not Whisper's, and is ignored).
- A rule the person undoes `UNDO_LIMIT` times is deleted if it was learned (a manual one is
  never deleted: the person typed it) and its pair is blocked for `BLOCK_DAYS`. The household's
  rules are never retired by one person's undo.
- Learned terms and rules unused for `EXPIRE_DAYS`, and candidates not seen for as long, are
  pruned daily (`prune_vocabulary_loop`); manual rows never.

Only a session that went through fogar-transcriber with vocabulary support teaches (D-V13): the
bridge and the dictation route note per device whether their last delivered final did
(`finals`); ElevenLabs, a fallback that picked ElevenLabs, an older transcriber or no recent
final means nothing is sent and nothing counted.

**Privacy: the texts, candidates and rules are personal data.** Nothing here logs one or puts
one in an error; the failures log their type only. The learning is best-effort: whatever fails
answers as if nothing was learned.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, cast

from sqlalchemy import CursorResult, case, delete, func, or_, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, col, select

from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import (
    VocabularyCandidateRecord,
    VocabularyReplacementRecord,
    VocabularyTermRecord,
)
from fogar_gateway.services import transcriber_candidates as tc
from fogar_gateway.services import vocabulary as vocab
from fogar_gateway.services.reconnection import describe_error

logger = logging.getLogger(__name__)

THRESHOLD: Final = {"vocabulary": 2, "replacement": 3}
UNDO_LIMIT: Final = 2
BLOCK_DAYS: Final = 60
EXPIRE_DAYS: Final = 60
PRUNE_EVERY_S: Final = 86_400
FINALS_TTL_S: Final = 1800.0  # 30 minutes: a dictation is often corrected long after it was said
FINALS_MAX: Final = 1024


class LastFinals:
    """Per device: did its most recent delivered final come from a session with vocabulary
    support (fogar-transcriber that took the lists)? In memory, bounded (`FINALS_MAX` devices,
    the oldest forgotten) and short lived (`FINALS_TTL_S`); gone on restart, which only means a
    correction waits for the next dictation to count."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._seen: OrderedDict[str, tuple[bool, float]] = OrderedDict()

    def note(self, device_id: str, supported: bool) -> None:
        self._seen[device_id] = (supported, self._clock())
        self._seen.move_to_end(device_id)
        while len(self._seen) > FINALS_MAX:
            self._seen.popitem(last=False)

    def supported(self, device_id: str) -> bool:
        entry = self._seen.get(device_id)
        return entry is not None and entry[0] and self._clock() - entry[1] <= FINALS_TTL_S

    def reset(self) -> None:
        self._seen.clear()


finals = LastFinals()


@dataclass(frozen=True)
class Outcome:
    """What the person is told: the rows just learned (`{id, term}`, `{id, from, to}`, the ids of
    the `/me/vocabulary` rows, for «Deshacer») and the `r<id>` of the rules retired by undoing."""

    terms: tuple[dict[str, Any], ...] = ()
    rules: tuple[dict[str, Any], ...] = ()
    retired: tuple[str, ...] = ()


NOTHING = Outcome()


# --- counting -----------------------------------------------------------------------------------


def _owners(model: Any, user_id: str) -> Any:
    return or_(col(model.user_id).is_(None), model.user_id == user_id)


def _known(home_id: str, user_id: str, c: tc.Candidate, now: datetime) -> bool:
    """True when the person (or the household) already has what `c` would teach. The use of the
    person's **own** row is noted so it does not expire while it keeps coming up; the
    household's rows are read-only here: one person's corrections never move what another
    person's words rank or expire by."""
    terms: Any = VocabularyTermRecord  # `Any`: mypy types a model's columns as plain values
    rules: Any = VocabularyReplacementRecord
    with Session(get_engine()) as session:
        if c.kind == "vocabulary":
            found = session.exec(
                select(terms.id, terms.user_id).where(
                    terms.home_id == home_id, _owners(terms, user_id),
                    terms.term_key == vocab.key_of(c.term),
                )
            ).all()
            own = [row_id for row_id, owner in found if owner == user_id]
            if own:
                session.execute(
                    update(terms).where(col(terms.id).in_(own))
                    .values(hits=terms.hits + 1, last_used_at=now)
                )
                session.commit()
            return bool(found)
        found = session.exec(
            select(rules.id, rules.user_id, rules.to_text).where(
                rules.home_id == home_id, _owners(rules, user_id),
                rules.from_key == vocab.key_of(c.heard),
            )
        ).all()
        own = [row_id for row_id, owner, to_text in found if owner == user_id and to_text == c.term]
        if own:
            session.execute(
                update(rules).where(col(rules.id).in_(own)).values(last_used_at=now)
            )
            session.commit()
        # A rule with this `from` and another `to` is not replaced by a correction: the person
        # edits or deletes it themselves, so nothing is counted for it either.
        return bool(found)


def _count(home_id: str, user_id: str, c: tc.Candidate, now: datetime) -> bool:
    """Counts one more time `c` was proposed; True when it just reached its threshold (and was
    not blocked). Its row stays until `_learn` succeeds.

    One atomic upsert, so two corrections at once lose no count and a concurrent first insert
    is no `IntegrityError`. While the pair is blocked nothing moves; once the block ran out it
    counts again, from where it was."""
    table: Any = VocabularyCandidateRecord.__table__  # type: ignore[attr-defined]
    blocked = table.c.blocked_until > now  # of the existing row: a block still running
    upsert = sqlite_insert(table).values(
        home_id=home_id, user_id=user_id, kind=c.kind, heard=c.heard,
        heard_key=vocab.key_of(c.heard), term=c.term, term_key=vocab.key_of(c.term),
        count=1, first_seen=now, last_seen=now,
    )
    upsert = upsert.on_conflict_do_update(
        index_elements=[table.c.home_id, table.c.user_id, table.c.kind, table.c.heard_key,
                        table.c.term_key],
        set_={
            "count": case((blocked, table.c.count), else_=table.c.count + 1),
            "last_seen": case((blocked, table.c.last_seen), else_=now),
            "blocked_until": case((blocked, table.c.blocked_until), else_=None),
        },
    ).returning(table.c.count, table.c.blocked_until)
    with Session(get_engine()) as session:
        count, still_blocked = session.execute(upsert).one()
        session.commit()
    return still_blocked is None and count >= THRESHOLD[c.kind]


def _forget(home_id: str, user_id: str, c: tc.Candidate) -> None:
    with Session(get_engine()) as session:
        session.execute(
            delete(VocabularyCandidateRecord).where(
                col(VocabularyCandidateRecord.home_id) == home_id,
                col(VocabularyCandidateRecord.user_id) == user_id,
                col(VocabularyCandidateRecord.kind) == c.kind,
                col(VocabularyCandidateRecord.heard_key) == vocab.key_of(c.heard),
                col(VocabularyCandidateRecord.term_key) == vocab.key_of(c.term),
            )
        )
        session.commit()


def _learn(home_id: str, user_id: str, c: tc.Candidate) -> dict[str, Any] | None:
    """Stores what `c` teaches (`source="learned"`, the same validation and cap as a typed one);
    the new row's view, or None when it was already there or cannot be stored."""
    try:
        if c.kind == "vocabulary":
            view, created = vocab.add_term(home_id, user_id, c.term, "learned")
        else:
            view, created = vocab.add_rule(home_id, user_id, c.heard, c.term, "learned")
    except (vocab.VocabularyFull, vocab.RuleExists):
        return None  # nothing to forget to make room / a rule for that `from` appeared meanwhile
    _forget(home_id, user_id, c)
    return view if created else None


# --- undo ------------------------------------------------------------------------------------------


def _undo(home_id: str, user_id: str, ref: vocab.RuleRef, now: datetime) -> bool:
    """The person reverted rule `ref`: one more undo; a learned rule at `UNDO_LIMIT` is deleted
    and its pair blocked for `BLOCK_DAYS`. True when it was retired."""
    rules, cands = VocabularyReplacementRecord, VocabularyCandidateRecord
    with Session(get_engine()) as session:
        rule = session.exec(
            select(rules).where(rules.id == ref.row_id, rules.home_id == home_id,
                                rules.user_id == user_id)
        ).first()
        if rule is None:
            return False
        rule.undo_count += 1
        retired = rule.undo_count >= UNDO_LIMIT and rule.source == "learned"
        if retired:
            blocked = session.exec(
                select(cands).where(
                    cands.home_id == home_id, cands.user_id == user_id,
                    cands.kind == "replacement", cands.heard_key == rule.from_key,
                    cands.term_key == vocab.key_of(rule.to_text),
                )
            ).first()
            if blocked is None:
                blocked = cands(
                    home_id=home_id, user_id=user_id, kind="replacement", heard=rule.from_text,
                    heard_key=rule.from_key, term=rule.to_text,
                    term_key=vocab.key_of(rule.to_text), first_seen=now, last_seen=now,
                )
                session.add(blocked)
            blocked.count = 0
            blocked.last_seen = now
            blocked.blocked_until = now + timedelta(days=BLOCK_DAYS)
            session.delete(rule)
        session.commit()
        return retired


# --- one correction --------------------------------------------------------------------------------


def apply(
    home_id: str, user_id: str, answer: tc.Answer, sent: list[vocab.RuleRef], now: datetime
) -> Outcome:
    """Counts and learns what the transcriber answered (sync: callers use a thread). `sent` are
    the rules it was told about: only those can be reported undone."""
    mine = {r.id: r for r in sent if r.mine}
    retired = [
        i for i in dict.fromkeys(answer.undone) if i in mine and _undo(home_id, user_id, mine[i], now)
    ]
    terms: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for c in answer.candidates:
        pair = (c.kind, vocab.key_of(c.heard), vocab.key_of(c.term))
        if pair in seen:
            continue  # the transcriber says each pair once; a pair is never counted twice at once
        seen.add(pair)
        if _known(home_id, user_id, c, now) or not _count(home_id, user_id, c, now):
            continue
        if (view := _learn(home_id, user_id, c)) is not None:
            (terms if c.kind == "vocabulary" else rules).append(view)
    return Outcome(
        tuple({"id": t["id"], "term": t["term"]} for t in terms),
        tuple({"id": r["id"], "from": r["from"], "to": r["to"]} for r in rules),
        tuple(retired),
    )


async def correct(
    device_id: str, home_id: str, user_id: str, dictated: str, edited: str,
    applied_ids: Iterable[str], *, candidates: tc.CandidatesClient = tc.client,
) -> Outcome:
    """What a person's correction teaches. Nothing (and no call) when the text did not change,
    when the device's last final did not come from a fogar session that took the vocabulary
    (D-V13) or when the transcriber is known not to have the endpoint; a transcriber or database
    failure also answers `NOTHING`."""
    if dictated == edited or not finals.supported(device_id) or candidates.unsupported:
        return NOTHING
    try:
        sent = await asyncio.to_thread(
            vocab.rules_by_ids, home_id, user_id, applied_ids, tc.MAX_APPLIED
        )
        answer = await candidates.fetch(
            dictated, edited, [(r.id, r.from_text, r.to_text) for r in sent]
        )
        if answer is None:
            return NOTHING
        return await asyncio.to_thread(apply, home_id, user_id, answer, sent, datetime.now(UTC))
    except Exception as e:  # noqa: BLE001 — boundary: learning is best-effort, never an error
        logger.warning("vocabulary: learning failed (%s)", describe_error(e))
        return NOTHING


# --- expiry ------------------------------------------------------------------------------------------


def prune(now: datetime) -> int:
    """Forgets what nobody uses: learned terms and rules not used (or, never used, not created)
    for `EXPIRE_DAYS`, and candidates not seen for as long (unless still blocked). Manual rows
    are never touched. Returns the rows deleted."""
    cut = now.astimezone(UTC) - timedelta(days=EXPIRE_DAYS)
    terms, rules, cands = VocabularyTermRecord, VocabularyReplacementRecord, VocabularyCandidateRecord
    removed = 0
    with Session(get_engine()) as session:
        for model in (terms, rules):
            result = session.execute(
                delete(model).where(
                    col(model.source) == "learned",
                    func.coalesce(col(model.last_used_at), col(model.created_at)) < cut,
                )
            )
            removed += cast("CursorResult[Any]", result).rowcount
        result = session.execute(
            delete(cands).where(
                col(cands.last_seen) < cut,
                or_(col(cands.blocked_until).is_(None), col(cands.blocked_until) < now),
            )
        )
        removed += cast("CursorResult[Any]", result).rowcount
        session.commit()
    return removed


async def prune_vocabulary_loop() -> None:
    """The expiry: once at start and then every `PRUNE_EVERY_S`. The lifespan starts it and its
    `Teardown` cancels it."""
    while True:
        try:
            removed = await asyncio.to_thread(prune, datetime.now(UTC))
        except Exception as e:  # noqa: BLE001 — boundary: background task; retried on the next round
            logger.warning("vocabulary: expiry failed (%s)", describe_error(e))
        else:
            if removed:
                logger.info("vocabulary: expired rows n=%d", removed)
        await asyncio.sleep(PRUNE_EVERY_S)
