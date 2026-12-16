"""Learning the vocabulary from corrections (JGW 2026-12-15, G2; D-V9..D-V19).

The gateway pairs what a person dictated with the message they then sent
(`services/pending_dictations.py`, `Pairing`): what they saw, what they sent and which of the
rules reported applied are in play; no client has to report anything. The transcriber says which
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
bridge and the dictation route only remember a final that did; ElevenLabs, a fallback that
picked ElevenLabs or an older transcriber leave nothing to pair, so nothing is sent or counted.
A text over 2048 bytes (the transcriber's limit) is not learned from (D-V19).

**Privacy: the texts, candidates and rules are personal data.** The two texts live only in
memory (the dictation at most ten minutes, the message only while its call runs) and are never
written to disk, logged or put in an error; the failures log their type only. The learning is
best-effort and in the background, never delaying a send: whatever fails is as if nothing was
learned.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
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
from fogar_gateway.models.schemas import Client
from fogar_gateway.services import transcriber_candidates as tc
from fogar_gateway.services import vocabulary as vocab
from fogar_gateway.services.pending_dictations import MAX_BYTES, Pending, PendingDictations, size
from fogar_gateway.services.reconnection import describe_error

logger = logging.getLogger(__name__)

THRESHOLD: Final = {"vocabulary": 2, "replacement": 3}
UNDO_LIMIT: Final = 2
BLOCK_DAYS: Final = 60
EXPIRE_DAYS: Final = 60
PRUNE_EVERY_S: Final = 86_400
MAX_CANDIDATES: Final = 500  # counter rows per person; blocked ones are kept
NEW_PER_CALL: Final = tc.MAX_CANDIDATES  # candidates looked at per correction (so new rows)


@dataclass(frozen=True)
class Outcome:
    """What the person is told (`vocabulary_learned` on their `/events`): the rows just learned
    (`{id, term}`, `{id, from, to}`, the ids of the `/me/vocabulary` rows, for «Deshacer») and
    the `r<id>` of the rules retired by undoing."""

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
        same_from = session.exec(
            select(rules.id, rules.user_id, rules.to_text).where(
                rules.home_id == home_id, _owners(rules, user_id),
                rules.from_key == vocab.key_of(c.heard),
            )
        ).all()
        own = [row_id for row_id, owner, to_text in same_from if owner == user_id and to_text == c.term]
        if own:
            session.execute(
                update(rules).where(col(rules.id).in_(own)).values(last_used_at=now)
            )
            session.commit()
        # A rule with this `from` and another `to` is not replaced by a correction: the person
        # edits or deletes it themselves, so nothing is counted for it either.
        return bool(same_from)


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
    upsert_row = upsert.on_conflict_do_update(
        index_elements=[table.c.home_id, table.c.user_id, table.c.kind, table.c.heard_key,
                        table.c.term_key],
        set_={
            "count": case((blocked, table.c.count), else_=table.c.count + 1),
            "last_seen": case((blocked, table.c.last_seen), else_=now),
            "blocked_until": case((blocked, table.c.blocked_until), else_=None),
        },
    ).returning(table.c.count, table.c.blocked_until)
    cands: Any = VocabularyCandidateRecord
    with Session(get_engine()) as session:
        if c.kind == "vocabulary" and session.exec(  # the word itself was deleted: any hearing
            select(cands.id).where(
                cands.home_id == home_id, cands.user_id == user_id, cands.kind == "vocabulary",
                cands.heard_key == "", cands.term_key == vocab.key_of(c.term),
                cands.blocked_until > now,
            )
        ).first() is not None:
            return False
        known = session.exec(
            select(cands.id).where(
                cands.home_id == home_id, cands.user_id == user_id, cands.kind == c.kind,
                cands.heard_key == vocab.key_of(c.heard), cands.term_key == vocab.key_of(c.term),
            )
        ).first()
        if known is None and not _make_room(session, home_id, user_id, now):
            return False  # a person with nothing but blocked pairs at the cap counts nothing new
        count, still_blocked = session.execute(upsert_row).one()
        session.commit()
    return still_blocked is None and count >= THRESHOLD[c.kind]


def _make_room(session: Session, home_id: str, user_id: str, now: datetime) -> bool:
    """A person keeps at most `MAX_CANDIDATES` rows: at the cap the oldest one not blocked (by
    `last_seen`) is deleted for a new one. False when they are all blocked. Soft under
    concurrency, like the cap of the terms."""
    cands: Any = VocabularyCandidateRecord
    mine = (cands.home_id == home_id, cands.user_id == user_id)
    if session.exec(select(func.count()).select_from(cands).where(*mine)).one() < MAX_CANDIDATES:
        return True
    oldest = session.exec(
        select(cands.id)
        .where(*mine, or_(col(cands.blocked_until).is_(None), cands.blocked_until <= now))
        .order_by(cands.last_seen, cands.id).limit(1)
    ).first()
    if oldest is None:
        return False
    session.execute(delete(cands).where(col(cands.id) == oldest))
    return True


def _block(
    session: Session, home_id: str, user_id: str, kind: str, heard: str, term: str, now: datetime
) -> None:
    """Blocks a pair for `BLOCK_DAYS` (nothing is counted for it until then), in the caller's
    transaction: one upsert, whatever row there was. The block outranks the cap: with every row
    blocked it is still written."""
    table: Any = VocabularyCandidateRecord.__table__  # type: ignore[attr-defined]
    until = now + timedelta(days=BLOCK_DAYS)
    heard_key, term_key = vocab.key_of(heard), vocab.key_of(term)
    exists = session.execute(
        select(table.c.id).where(
            table.c.home_id == home_id, table.c.user_id == user_id, table.c.kind == kind,
            table.c.heard_key == heard_key, table.c.term_key == term_key,
        )
    ).first()
    if exists is None:
        _make_room(session, home_id, user_id, now)
    session.execute(
        sqlite_insert(table)
        .values(
            home_id=home_id, user_id=user_id, kind=kind, heard=heard, heard_key=heard_key,
            term=term, term_key=term_key, count=0, first_seen=now, last_seen=now,
            blocked_until=until,
        )
        .on_conflict_do_update(
            index_elements=[table.c.home_id, table.c.user_id, table.c.kind, table.c.heard_key,
                            table.c.term_key],
            set_={"count": 0, "last_seen": now, "blocked_until": until},
        )
    )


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
    rules = VocabularyReplacementRecord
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
            _block(session, home_id, user_id, "replacement", rule.from_text, rule.to_text, now)
            session.delete(rule)
        session.commit()
        return retired


def block_learned(session: Session, row: Any, now: datetime | None = None) -> None:
    """The person deleted `row` (their own term or rule) — D-V9, «it is withdrawn if the person
    deletes it»: a learned one blocks its pair for `BLOCK_DAYS`, in the transaction of the
    delete, so it is not learned again from the next corrections. A manual one is a plain
    delete (the person typed it; nothing was learned). A term has no `heard` of its own: its
    block is on the word alone (`heard_key` empty), which `_count` checks for any hearing."""
    if row.source != "learned" or row.user_id is None:
        return
    now = now or datetime.now(UTC)
    if isinstance(row, VocabularyReplacementRecord):
        _block(session, row.home_id, row.user_id, "replacement", row.from_text, row.to_text, now)
    else:
        _block(session, row.home_id, row.user_id, "vocabulary", "", row.term, now)


def _kept(home_id: str, user_id: str, row_ids: list[int]) -> None:
    """The person let these rules stand in a message they edited: their undos are no longer
    «in a row» (`UNDO_LIMIT` is two undos with no use in between), so the counter starts over."""
    rules: Any = VocabularyReplacementRecord
    with Session(get_engine()) as session:
        session.execute(
            update(rules)
            .where(col(rules.id).in_(row_ids), rules.home_id == home_id, rules.user_id == user_id,
                   rules.undo_count > 0)
            .values(undo_count=0)
        )
        session.commit()


# --- one correction --------------------------------------------------------------------------------


def apply(
    home_id: str, user_id: str, answer: tc.Answer, sent: list[vocab.RuleRef], now: datetime,
    dictated: str, edited: str,
) -> Outcome:
    """Counts and learns what the transcriber answered (sync: callers use a thread). `sent` are
    the rules it was told about: only those can be reported undone. Defence in depth, whatever
    the transcriber says: a candidate only counts when its `heard` is in what the person saw
    (`dictated`) and its `term` in what they sent (`edited`), so a transcriber that is wrong or
    hostile cannot teach words the person never said or typed."""
    mine = {r.id: r for r in sent if r.mine}
    undone = set(answer.undone)
    if kept := [r.row_id for r in mine.values() if r.id not in undone]:
        _kept(home_id, user_id, kept)
    retired = [
        i for i in dict.fromkeys(answer.undone) if i in mine and _undo(home_id, user_id, mine[i], now)
    ]
    terms: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    plausible = [
        c for c in answer.candidates if vocab.appears(c.heard, dictated) and vocab.appears(c.term, edited)
    ]
    for c in plausible[:NEW_PER_CALL]:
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


# The lock of each person with a call in flight or waiting; forgotten when nobody holds it.
_locks: weakref.WeakValueDictionary[str, asyncio.Semaphore] = weakref.WeakValueDictionary()


def _person_lock(user_id: str) -> asyncio.Semaphore:
    lock = _locks.get(user_id)
    if lock is None:
        lock = _locks[user_id] = asyncio.Semaphore(1)
    return lock


async def learn(
    p: Pending, edited: str, *, candidates: tc.CandidatesClient = tc.client
) -> Outcome:
    """What a dictation and the message it became teach. Nothing (and no call) when the dictation
    was too long or is the message itself, when the message is over the transcriber's limit
    (D-V19) or when the transcriber is known not to have the endpoint; a transcriber or database
    failure also answers `NOTHING`. A message that is the dictation unchanged still lets the
    person's own applied rules stand (their undos start over, with no call to the transcriber)."""
    dictated, home_id, user_id = p.text, p.home_id, p.user_id
    if p.too_long or not dictated:
        return NOTHING
    unchanged = dictated.strip() == edited.strip()
    if unchanged and not p.applied:
        return NOTHING
    if not unchanged and (size(edited) > MAX_BYTES or candidates.unsupported):
        return NOTHING
    try:
        sent = await asyncio.to_thread(
            vocab.rules_by_ids, home_id, user_id, p.applied, tc.MAX_APPLIED
        )
        if unchanged:
            if kept := [r.row_id for r in sent if r.mine]:
                await asyncio.to_thread(_kept, home_id, user_id, kept)
            return NOTHING
        # One call to the transcriber at a time per person: a client in a loop cannot pile up
        # requests on it (the rest of its corrections wait their turn, each bounded by the
        # client's own timeout).
        async with _person_lock(user_id):
            answer = await candidates.fetch(
                dictated, edited, [(r.id, r.from_text, r.to_text) for r in sent]
            )
        if answer is None:
            return NOTHING
        return await asyncio.to_thread(
            apply, home_id, user_id, answer, sent, datetime.now(UTC), dictated, edited
        )
    except Exception as e:  # noqa: BLE001 — boundary: learning is best-effort, never an error
        logger.warning("vocabulary: learning failed (%s)", describe_error(e))
        return NOTHING


class Pairing:
    """The dictations waiting for their message and what happens when it is sent
    (`app.state.vocabulary_pairing`; the bridge, the dictation route and the HTTP send paths use
    it). `notify(home_id, user_id, event)` tells the person what was learned (their devices' `/events`
    in that home)."""

    def __init__(
        self,
        notify: Callable[[str, str, dict[str, Any]], None] | None = None,
        candidates: tc.CandidatesClient | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.pending = PendingDictations(clock)
        self._notify = notify
        self._candidates = candidates or tc.client
        self._tasks: set[asyncio.Task[None]] = set()

    def note_final(self, client: Client, text: str, applied: Iterable[str] = ()) -> str | None:
        """A final of a session that took the vocabulary reached the person. Its `dictation_id`,
        for the client to send back; None when there is nobody to learn for."""
        try:
            return self.pending.note(client, text, applied)
        except Exception as e:  # noqa: BLE001 — boundary: bookkeeping never breaks a dictation
            logger.warning("vocabulary: could not keep the dictation (%s)", describe_error(e))
            return None

    def message_sent(self, client: Client, text: str, dictation_id: str | None = None) -> None:
        """`client` sent `text`: pair it with the dictation it answers, if any, and learn from
        the pair in the background (this returns at once, so a send is never delayed). Call it
        from a running event loop, once the message was accepted. Never raises."""
        try:
            pending = self.pending.take(client, dictation_id)
            if pending is None:
                return
            task = asyncio.create_task(self._run(pending, text), name="vocabulary_learning")
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        except Exception as e:  # noqa: BLE001 — boundary: learning never breaks a send
            logger.warning("vocabulary: could not pair the message (%s)", describe_error(e))

    def forget(self, device_id: str | None = None, user_id: str | None = None) -> None:
        """A device was retired, deactivated or re-keyed, or a person deactivated or deleted:
        the dictations waiting for them are dropped, not left for a later message. (A learning
        already in flight finishes: its message was sent before.) Never raises."""
        try:
            self.pending.forget(device_id, user_id)
        except Exception as e:  # noqa: BLE001 — boundary: bookkeeping never breaks a revocation
            logger.warning("vocabulary: could not forget the dictations (%s)", describe_error(e))

    async def _run(self, pending: Pending, edited: str) -> None:
        outcome = await learn(pending, edited, candidates=self._candidates)
        if outcome == NOTHING or self._notify is None:
            return
        try:
            self._notify(pending.home_id, pending.user_id, {
                "type": "vocabulary_learned",
                "learned": [
                    *({"kind": "term", **t} for t in outcome.terms),
                    *({"kind": "rule", **r} for r in outcome.rules),
                ],
                "retired": list(outcome.retired),
            })
        except Exception as e:  # noqa: BLE001 — boundary: the notice is best-effort
            logger.warning("vocabulary: could not tell the person (%s)", describe_error(e))

    async def aclose(self) -> None:
        """Stops the learning in flight and forgets every dictation (the lifespan teardown)."""
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self.pending.reset()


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
