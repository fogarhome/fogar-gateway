"""Per-person and per-household speech vocabulary (JGW 2026-12-15, G1).

The words the transcriber should expect (`vocabulary_terms`) and the rules it applies to its
text (`vocabulary_replacements`), of one person (`user_id`) or of the household (`user_id`
None). The gateway stores and counts; every text rule lives in fogar-transcriber (D-V10).

**Privacy: the texts are personal data.** Nothing here logs one, and no error carries one:
`InvalidText` only says which kind of text and why it failed. Callers never put them in
`audit_events` either. Everything is sync (callers use `asyncio.to_thread`).

Limits are the transcriber's own (`clients/API_GUIDE.md`, `start.vocabulary` /
`start.replacements`): a term 1-40 bytes, a rule's `from`/`to` 1-60 bytes, no control,
invisible or bidi characters, trimmed. Per owner at most `MAX_PER_OWNER` terms and as many rules;
an insert at the cap, manual or learned, forgets the least used learned row (never a manual
one), so what the person types is only refused (`VocabularyFull`) when every row is manual; a
learned insert into an all-manual list is refused too. The cap is soft under concurrent adds
(two inserts can both see 199 and leave 201): the count and the insert are not one atomic step.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import unicodedata
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any, Literal, NamedTuple, cast

from sqlalchemy import func, or_, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlmodel import Session, col, select

from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import VocabularyReplacementRecord, VocabularyTermRecord
from fogar_gateway.models.schemas import Client
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.speech.ports import Replacement

logger = logging.getLogger(__name__)

Source = Literal["manual", "learned"]
OnChange = Callable[[Session, int], None]  # runs in the transaction of a write (`session`, row id)
BeforeDelete = Callable[[Session, Any], None]  # runs in the transaction of a delete (`session`, row)

TERM_MAX_BYTES = 40
RULE_MAX_BYTES = 60
MAX_PER_OWNER = 200  # terms, and rules, of one person (or of the household)
MAX_TERMS_SENT = 100  # `start.vocabulary`
MAX_RULES_SENT = 200  # `start.replacements`

# Control (Cc), format (Cf: zero-width, bidi marks and embeddings, BOM), line/paragraph
# separators, surrogates, private use and unassigned: never part of a word to dictate.
_FORBIDDEN = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn"})
_RULE_ID = re.compile(r"r([0-9]{1,18})")


class InvalidText(ValueError):
    """A submitted text does not fit. Never carries the text: only `error` (`empty`, `length`
    or `chars`), which the routes show as the code."""

    def __init__(self, error: str) -> None:
        super().__init__(error)
        self.error = error


class VocabularyFull(Exception):
    """The owner is at `MAX_PER_OWNER` and nothing may be forgotten to make room."""


class VocabularyBusy(Exception):
    """The database could not take the write now (locked, unavailable). Carries nothing: the
    driver's error is dropped, its text could hold a vocabulary text."""


class VocabularyConflict(Exception):
    """The write kept failing a constraint after a retry. Carries nothing, as `VocabularyBusy`."""


class RuleExists(Exception):
    """A rule with this `from` already exists with another `to`: the caller deletes it first."""


def _db_errors[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """A write whose database failure says nothing: `OperationalError` becomes `VocabularyBusy`
    and is raised `from None` (no cause or context: a traceback or log line could print the
    statement's parameters, i.e. a text)."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return fn(*args, **kwargs)
        except OperationalError:
            raise VocabularyBusy from None

    return wrapper


def clean(text: object, max_bytes: int) -> str:
    """`text` trimmed and NFC-normalized (so a decomposed `e` + accent is the same word as `é`
    and counts as the bytes it will be stored with), or `InvalidText` (empty, over `max_bytes`
    UTF-8 bytes, or a forbidden character). Never echoes the text."""
    if not isinstance(text, str):
        raise InvalidText("type")
    value = unicodedata.normalize("NFC", text).strip()
    if not value:
        raise InvalidText("empty")
    if len(value.encode("utf-8", "surrogatepass")) > max_bytes:
        raise InvalidText("length")
    if any(unicodedata.category(ch) in _FORBIDDEN for ch in value):
        raise InvalidText("chars")
    return value


def key_of(text: str) -> str:
    """What a duplicate is judged by: case-insensitive, accents and the rest kept."""
    return text.casefold()


def _owned(model: Any, home_id: str, user_id: str | None) -> list[Any]:
    owner = col(model.user_id).is_(None) if user_id is None else model.user_id == user_id
    return [model.home_id == home_id, owner]


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _term_view(row: VocabularyTermRecord) -> dict[str, Any]:
    return {
        "id": row.id, "term": row.term, "source": row.source, "hits": row.hits,
        "created_at": _iso(row.created_at), "last_used_at": _iso(row.last_used_at),
    }


def _rule_view(row: VocabularyReplacementRecord) -> dict[str, Any]:
    return {
        "id": row.id, "from": row.from_text, "to": row.to_text, "source": row.source,
        "created_at": _iso(row.created_at), "last_used_at": _iso(row.last_used_at),
    }


def _make_room(session: Session, model: Any, owned: list[Any], order: list[Any]) -> None:
    """Under the cap, nothing. At it: the least used learned row is deleted to make room (C-G6),
    for a manual insert as for a learned one; with nothing learned to forget it is
    `VocabularyFull`. Soft under concurrency: two adds can both pass the count."""
    count = session.exec(select(func.count()).select_from(model).where(*owned)).one()
    if count < MAX_PER_OWNER:
        return
    victim = session.exec(
        select(model).where(*owned, model.source == "learned").order_by(*order).limit(1)
    ).first()
    if victim is None:
        raise VocabularyFull
    session.delete(victim)


# --- terms -------------------------------------------------------------------------------------


def list_terms(home_id: str, user_id: str | None) -> list[dict[str, Any]]:
    with Session(get_engine()) as session:
        rows = session.exec(
            select(VocabularyTermRecord)
            .where(*_owned(VocabularyTermRecord, home_id, user_id))
            .order_by(col(VocabularyTermRecord.id))
        ).all()
        return [_term_view(r) for r in rows]


@_db_errors
def add_term(
    home_id: str, user_id: str | None, term: str, source: Source = "manual", *,
    on_change: OnChange | None = None,
) -> tuple[dict[str, Any], bool]:
    """Stores a term already `clean`ed: `(view, created)`. One already there (any case) is
    returned as it is (a manual add makes it manual); `VocabularyFull` at the cap.
    `on_change(session, row id)` runs in the transaction of a new row or of a learned one made
    manual (the audit row of a household write: if it raises, nothing is stored)."""
    model = VocabularyTermRecord
    owned = _owned(model, home_id, user_id)
    key = key_of(term)
    for attempt in (0, 1):
        with Session(get_engine()) as session:
            existing = session.exec(select(model).where(*owned, model.term_key == key)).first()
            if existing is not None:
                if existing.source != "manual" and source == "manual":
                    existing.source = "manual"  # the person typed it: no longer forgettable
                    if on_change is not None:  # a household change: its audit row too
                        session.flush()
                        on_change(session, cast(int, existing.id))
                    session.commit()
                    session.refresh(existing)
                return _term_view(existing), False
            _make_room(
                session, model, owned,
                [col(model.hits), col(model.last_used_at), col(model.created_at), col(model.id)],
            )
            row = model(home_id=home_id, user_id=user_id, term=term, term_key=key, source=source)
            session.add(row)
            try:
                if on_change is not None:
                    session.flush()
                    on_change(session, cast(int, row.id))
                session.commit()
            except IntegrityError:
                session.rollback()  # a concurrent insert of the same key won: read it next round
                if attempt:
                    raise VocabularyConflict from None
                continue
            session.refresh(row)
            return _term_view(row), True
    raise AssertionError("unreachable")  # pragma: no cover


@_db_errors
def delete_term(
    home_id: str, user_id: str | None, term_id: int, *, on_change: OnChange | None = None,
    before_delete: BeforeDelete | None = None,
) -> bool:
    """False if it is not this owner's (or does not exist): the same 404 for both.
    `before_delete(session, row)` runs in the transaction of the delete (G2: a learned row the
    person deletes blocks its pair)."""
    with Session(get_engine()) as session:
        row = session.exec(
            select(VocabularyTermRecord).where(
                *_owned(VocabularyTermRecord, home_id, user_id), VocabularyTermRecord.id == term_id
            )
        ).first()
        if row is None:
            return False
        session.delete(row)
        if before_delete is not None:
            before_delete(session, row)
        if on_change is not None:
            on_change(session, term_id)
        session.commit()
        return True


# --- replacement rules ---------------------------------------------------------------------------


def list_rules(home_id: str, user_id: str | None) -> list[dict[str, Any]]:
    with Session(get_engine()) as session:
        rows = session.exec(
            select(VocabularyReplacementRecord)
            .where(*_owned(VocabularyReplacementRecord, home_id, user_id))
            .order_by(col(VocabularyReplacementRecord.id))
        ).all()
        return [_rule_view(r) for r in rows]


@_db_errors
def add_rule(
    home_id: str, user_id: str | None, from_text: str, to_text: str, source: Source = "manual",
    *, on_change: OnChange | None = None,
) -> tuple[dict[str, Any], bool]:
    """Like `add_term`, for a rule already `clean`ed. The same `from` (any case) with the same
    `to` is the same rule; with another `to` it is `RuleExists`."""
    model = VocabularyReplacementRecord
    owned = _owned(model, home_id, user_id)
    key = key_of(from_text)
    for attempt in (0, 1):
        with Session(get_engine()) as session:
            existing = session.exec(select(model).where(*owned, model.from_key == key)).first()
            if existing is not None:
                if existing.to_text != to_text:
                    raise RuleExists
                if existing.source != "manual" and source == "manual":
                    existing.source = "manual"  # the person typed it: no longer forgettable
                    if on_change is not None:  # a household change: its audit row too
                        session.flush()
                        on_change(session, cast(int, existing.id))
                    session.commit()
                    session.refresh(existing)
                return _rule_view(existing), False
            _make_room(
                session, model, owned,
                [col(model.last_used_at), col(model.created_at), col(model.id)],
            )
            row = model(
                home_id=home_id, user_id=user_id, from_text=from_text, from_key=key,
                to_text=to_text, source=source,
            )
            session.add(row)
            try:
                if on_change is not None:
                    session.flush()
                    on_change(session, cast(int, row.id))
                session.commit()
            except IntegrityError:
                session.rollback()
                if attempt:
                    raise VocabularyConflict from None
                continue
            session.refresh(row)
            return _rule_view(row), True
    raise AssertionError("unreachable")  # pragma: no cover


@_db_errors
def delete_rule(
    home_id: str, user_id: str | None, rule_id: int, *, on_change: OnChange | None = None,
    before_delete: BeforeDelete | None = None,
) -> bool:
    with Session(get_engine()) as session:
        row = session.exec(
            select(VocabularyReplacementRecord).where(
                *_owned(VocabularyReplacementRecord, home_id, user_id),
                VocabularyReplacementRecord.id == rule_id,
            )
        ).first()
        if row is None:
            return False
        session.delete(row)
        if before_delete is not None:
            before_delete(session, row)
        if on_change is not None:
            on_change(session, rule_id)
        session.commit()
        return True


# --- what a session sends the transcriber --------------------------------------------------------


def _ts(value: datetime | None) -> float:
    return value.timestamp() if value is not None else 0.0


class Lists(NamedTuple):
    """What a session's `start` carries."""

    vocabulary: tuple[str, ...]
    replacements: tuple[Replacement, ...]


NO_LISTS = Lists((), ())


def lists_for(home_id: str, user_id: str | None) -> Lists:
    """`Lists` for `start`, of a device: a personal one (`user_id`) gets its
    person's and the household's, a household one only the household's (C-G1). Personal wins a
    duplicate (case-insensitive term, same `from`).

    Terms (at most `MAX_TERMS_SENT`): manual first, then the most used (hits, then last used);
    the person's before the household's on a tie, then the newest first. A term in both lists is
    ranked by the better of its two rows and sent as the person spelled it, (what was just added is
    never the one cut at the cap). Rules (at most `MAX_RULES_SENT`): the person's first, then
    the household's, each newest first; ids are `r<db id>`."""
    with Session(get_engine()) as session:
        def mine(model: Any) -> Any:
            owner: Any = col(model.user_id).is_(None)
            if user_id is not None:
                owner = or_(owner, model.user_id == user_id)
            return model.home_id == home_id, owner

        terms = session.exec(
            select(VocabularyTermRecord).where(*mine(VocabularyTermRecord))
        ).all()
        rules = session.exec(
            select(VocabularyReplacementRecord).where(*mine(VocabularyReplacementRecord))
        ).all()

        def rank(r: VocabularyTermRecord) -> tuple[bool, int, float, bool, int]:
            return (
                r.source != "manual", -r.hits, -_ts(r.last_used_at), r.user_id is None, -cast(int, r.id)
            )

        # A term in both lists is one entry: ranked by its best row (manual wins, then use) but
        # spelled as the person has it.
        same_term: dict[str, list[VocabularyTermRecord]] = {}
        for t in terms:
            same_term.setdefault(t.term_key, []).append(t)
        ranked = sorted(same_term.values(), key=lambda group: min(rank(r) for r in group))
        sent = [min(group, key=lambda r: r.user_id is None) for group in ranked[:MAX_TERMS_SENT]]
        vocabulary = tuple(r.term for r in sent)

        best_rule: dict[str, VocabularyReplacementRecord] = {}
        for r in sorted(rules, key=lambda r: (r.user_id is None, -cast(int, r.id))):
            best_rule.setdefault(r.from_key, r)
        replacements = tuple(
            Replacement(f"r{r.id}", r.from_text, r.to_text)
            for r in sorted(best_rule.values(), key=lambda r: (r.user_id is None, -cast(int, r.id)))[
                :MAX_RULES_SENT
            ]
        )
    return Lists(vocabulary, replacements)


async def stt_lists(stt_name: str, client: Client) -> Lists:
    """The lists a new STT session of `client` sends: only the fogar provider takes them (a
    fallback is named after fogar, and when it picks ElevenLabs they are simply unused), so for
    ElevenLabs or `off` nothing is read. A failed read opens the session without them: voice
    works, only the personalisation is missing."""
    if stt_name != "fogar":
        return NO_LISTS
    try:
        return await asyncio.to_thread(lists_for, client.home_id, client.user_id)
    except Exception as e:  # noqa: BLE001 — boundary: a vocabulary read never stops a voice session
        logger.warning("vocabulary: could not read the lists (%s)", describe_error(e))
        return NO_LISTS


class RuleRef(NamedTuple):
    """A rule a final reported applied, as the client names it back: `id` is `r<db id>`; `mine` is
    False for the household's (a person never retires those by undoing)."""

    id: str
    row_id: int
    from_text: str
    to_text: str
    mine: bool


def rules_by_ids(home_id: str, user_id: str, ids: Iterable[str], limit: int) -> list[RuleRef]:
    """The rules `ids` (`r<db id>`) name that are this person's own or the household's, in the
    order given, each once, at most `limit`. Another person's id, a malformed one or one that no
    longer exists is skipped silently: the caller cannot tell them apart (C-G5)."""
    wanted: dict[int, str] = {}
    for i in ids:
        # `_RULE_ID` caps the digits at 18: always inside SQLite's INTEGER.
        if (m := _RULE_ID.fullmatch(i)) and int(m.group(1)) not in wanted:
            wanted[int(m.group(1))] = i
        if len(wanted) >= limit:
            break
    if not wanted:
        return []
    model = VocabularyReplacementRecord
    with Session(get_engine()) as session:
        rows = session.exec(
            select(model).where(
                col(model.id).in_(list(wanted)), model.home_id == home_id,
                or_(col(model.user_id).is_(None), col(model.user_id) == user_id),
            )
        ).all()
    by_id = {cast(int, r.id): r for r in rows}
    return [
        RuleRef(name, rid, by_id[rid].from_text, by_id[rid].to_text, by_id[rid].user_id is not None)
        for rid, name in wanted.items() if rid in by_id
    ]


# --- usage -----------------------------------------------------------------------------------------


def mark_rules_used(home_id: str, rule_ids: Iterable[str]) -> None:
    """Bumps `last_used_at` of the rules the transcriber reported applied (`r<db id>`; anything
    else is ignored). One UPDATE, scoped to the home. Never raises: it is bookkeeping, a failure
    costs a stale date and is logged by type only."""
    ids = [int(m.group(1)) for i in rule_ids if (m := _RULE_ID.fullmatch(i))]
    if not ids:
        return
    try:
        with Session(get_engine()) as session:
            session.execute(
                update(VocabularyReplacementRecord)
                .where(
                    col(VocabularyReplacementRecord.id).in_(ids),
                    col(VocabularyReplacementRecord.home_id) == home_id,
                )
                .values(last_used_at=datetime.now(UTC))
            )
            session.commit()
    except Exception as e:  # noqa: BLE001 — boundary: usage bookkeeping never breaks a dictation
        logger.warning("vocabulary: usage bookkeeping failed (%s)", describe_error(e))


async def note_applied(client: Client, rule_ids: tuple[str, ...]) -> None:
    """`mark_rules_used` from a session, in a thread."""
    await asyncio.to_thread(mark_rules_used, client.home_id, rule_ids)


def appears(needle: str, text: str) -> bool:
    """`needle` is in `text` as whole words, case-insensitively."""
    return re.search(rf"(?<!\w){re.escape(needle.casefold())}(?!\w)", text.casefold()) is not None


def mark_terms_seen(home_id: str, user_id: str | None, text: str) -> None:
    """A final reached the person: the terms of theirs (and of the household's) that really show
    up in it, as whole words, get `hits` and `last_used_at` bumped, so a learned word that keeps
    being said never expires (being merely *sent* in `start` does not count, D-V10). One SELECT
    and one UPDATE by ids. Never raises and never logs the text: it is bookkeeping, a failure
    costs a stale date and is logged by type only."""
    try:
        owner: Any = col(VocabularyTermRecord.user_id).is_(None)
        if user_id is not None:
            owner = or_(owner, col(VocabularyTermRecord.user_id) == user_id)
        with Session(get_engine()) as session:
            found = session.exec(
                select(VocabularyTermRecord.id, VocabularyTermRecord.term).where(
                    col(VocabularyTermRecord.home_id) == home_id, owner
                )
            ).all()
            ids = [row_id for row_id, term in found if appears(term, text)]
            if ids:
                session.execute(
                    update(VocabularyTermRecord)
                    .where(col(VocabularyTermRecord.id).in_(ids))
                    .values(
                        hits=col(VocabularyTermRecord.hits) + 1, last_used_at=datetime.now(UTC)
                    )
                )
                session.commit()
    except Exception as e:  # noqa: BLE001 — boundary: usage bookkeeping never breaks a dictation
        logger.warning("vocabulary: usage bookkeeping failed (%s)", describe_error(e))


async def note_seen(client: Client, text: str) -> None:
    """`mark_terms_seen` from a session, in a thread. Call it only for a final of a session whose
    server took the vocabulary (`vocabulary_supported`)."""
    await asyncio.to_thread(mark_terms_seen, client.home_id, client.user_id, text)
