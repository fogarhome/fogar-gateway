"""
vocabulary_routes.py
~~~~~~~~~~~~~~~~~~~~
The speech vocabulary (JGW 2026-12-15, G1): the words the transcriber should expect and the
rules it applies, of one person and of the household. The texts are personal data: no log line
and no `audit_events` row ever carries one, and no error echoes what was submitted.

- `/me/vocabulary[/replacements]`: the calling **person's** own (a personal device; a household
  device or the machine has no person: 403 `person_required`). Reads need `conversations:read`,
  writes `conversations:write`. Another person's id is the same 404 as one that does not exist.
- `/homes/{home_id}/vocabulary[/replacements]`: the household's, for admin/owner of that home
  (`home:read` + the `manage` actions, like the rest of `/home`; the row of a write goes in the
  transaction of the change). A home that is not yours is 404.

A person's writes are rate limited (`WRITES_PER_MINUTE`, 429 `too_many_writes` with
`Retry-After`): the limiter is in memory, per person, and forgotten on restart. The audit of a
`/me` write is best-effort (`audit_sync` never raises: a failure to write the row is logged by
type and does not undo the change); the household's is transactional (no row, no change).

A learned entry never comes through the add routes (G2 learns server-side, from
`POST /me/vocabulary/corrections`: the person's own, same scope and write budget); everything
added here is `manual`. An add at the cap forgets the least used learned row; with every row manual it is 409 `vocabulary_full`.
"""

import asyncio
import logging
import math
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlmodel import Session

from fogar_gateway.api.deps import (
    PersonalCaller,
    current_actor,
    current_principal,
    gate,
    require_scope,
)
from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import HomeRecord
from fogar_gateway.services import vocabulary as vocab
from fogar_gateway.services import vocabulary_learning as learning
from fogar_gateway.services.audit import add_audit, audit_sync
from fogar_gateway.services.authz import Actor, Decision, Principal
from fogar_gateway.services.scopes import CONVERSATIONS_READ, CONVERSATIONS_WRITE, HOME_READ

logger = logging.getLogger(__name__)

router = APIRouter(tags=["vocabulary"])

# A row id in a path: bounded to SQLite's INTEGER, or an absurd one would be a 500 (OverflowError).
RowId = Annotated[int, Path(ge=1, le=2**63 - 1)]

# What an audit row of a write may say: that it happened, to which kind of entry, never its text.
_TERM, _RULE = "term", "rule"


class TermBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    term: str

    @field_validator("term")
    @classmethod
    def _term(cls, value: str) -> str:
        return _checked(value, vocab.TERM_MAX_BYTES)


class RuleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    from_: str = Field(alias="from")  # `from` is a keyword
    to: str

    @field_validator("from_", "to")
    @classmethod
    def _text(cls, value: str) -> str:
        return _checked(value, vocab.RULE_MAX_BYTES)


CORRECTION_MAX_BYTES = 2048  # `dictated` and `edited`: the transcriber's own limit
MAX_APPLIED_IDS = 20
RULE_ID_MAX_CHARS = 64


class CorrectionBody(BaseModel):
    """A message the person edited before sending it: only the changed fragments (a few words of
    context are fine), what they saw and what they sent, and the ids of the rules the final
    reported applied (`transcription.applied_replacements`). Free text, so it is not `clean`ed;
    the validators raise a bare code, never the text."""

    model_config = ConfigDict(extra="forbid")
    dictated: str
    edited: str
    applied_replacements: list[str] = Field(default_factory=list, max_length=MAX_APPLIED_IDS)

    @field_validator("dictated", "edited")
    @classmethod
    def _fragment(cls, value: str) -> str:
        try:
            size = len(value.encode("utf-8"))
        except UnicodeEncodeError:  # a lone surrogate: not text
            raise ValueError("chars") from None
        if size > CORRECTION_MAX_BYTES:
            raise ValueError("length")
        return value

    @field_validator("applied_replacements")
    @classmethod
    def _ids(cls, value: list[str]) -> list[str]:
        if any(len(i) > RULE_ID_MAX_CHARS for i in value):
            raise ValueError("length")
        return value


def _checked(value: str, max_bytes: int) -> str:
    try:
        return vocab.clean(value, max_bytes)
    except vocab.InvalidText as e:
        raise ValueError(e.error) from None  # the code only, never the text (the 422 has no `input`)


def _error(status_code: int, code: str) -> HTTPException:
    return HTTPException(status_code, detail={"code": code})


@contextmanager
def _vocab_errors() -> Iterator[None]:
    """The service's failures as their HTTP answers, always `from None`: nothing that could hold
    a text (the driver's error, its statement) is kept as a cause."""
    try:
        yield
    except vocab.VocabularyFull:
        raise _error(status.HTTP_409_CONFLICT, "vocabulary_full") from None
    except vocab.RuleExists:
        raise _error(status.HTTP_409_CONFLICT, "rule_exists") from None
    except vocab.VocabularyConflict:
        raise _error(status.HTTP_409_CONFLICT, "vocabulary_conflict") from None
    except vocab.VocabularyBusy:
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, "database_busy") from None


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, detail="Not found")


# --- the person's own ----------------------------------------------------------------------------


async def _person(principal: Principal = Depends(current_principal)) -> PersonalCaller:
    """The calling person: a personal device. A household device or the machine has none."""
    if not isinstance(principal, PersonalCaller):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail={"code": "person_required"})
    return principal


Person = Annotated[PersonalCaller, Depends(_person)]

WRITES_PER_MINUTE = 30
_WINDOW_S = 60.0
_clock: Callable[[], float] = time.monotonic  # replaced in tests
_writes: dict[str, deque[float]] = {}  # person id -> times of the writes in the last window
_writes_lock = threading.Lock()


async def _write_budget(caller: Person) -> None:
    """Counts a write of the person; the one over `WRITES_PER_MINUTE` in a minute is a 429.
    A shortcut: a sliding window in memory per person, enough to stop a loop from filling the
    table or the audit; nothing is persisted."""
    now = _clock()
    with _writes_lock:
        window = _writes.setdefault(caller.user.id, deque())
        while window and window[0] <= now - _WINDOW_S:
            window.popleft()
        if len(window) >= WRITES_PER_MINUTE:
            wait = math.ceil(window[0] + _WINDOW_S - now)
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS, detail={"code": "too_many_writes"},
                headers={"Retry-After": str(max(1, wait))},
            )
        window.append(now)
        if len(_writes) > 1024:  # people who stopped writing: forget them
            for uid in [u for u, w in _writes.items() if not w or w[-1] <= now - _WINDOW_S]:
                del _writes[uid]


_READ = Depends(require_scope(CONVERSATIONS_READ))
_WRITE = Depends(require_scope(CONVERSATIONS_WRITE))
_ME_WRITE = [_WRITE, Depends(_write_budget)]


def _noted(actor: Actor, decision: Decision, kind: str, row_id: int | None, outcome: str) -> None:
    """A write happened: kind, row id and outcome, never a text."""
    audit_sync(
        actor, decision, resource_type="vocabulary", resource_id=str(row_id), target=kind,
        outcome=outcome,
    )


@router.get("/me/vocabulary", dependencies=[_READ, gate("self.vocabulary.read")])
def my_terms(caller: Person) -> list[dict[str, Any]]:
    return vocab.list_terms(caller.device.home_id, caller.user.id)


@router.post("/me/vocabulary", dependencies=_ME_WRITE)
def add_my_term(
    body: TermBody, response: Response, caller: Person,
    actor: Actor = Depends(current_actor), decision: Decision = gate("self.vocabulary.write"),
) -> dict[str, Any]:
    with _vocab_errors():
        view, created = vocab.add_term(caller.device.home_id, caller.user.id, body.term)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    if created:
        _noted(actor, decision, _TERM, view["id"], "added")
    return view


@router.delete(
    "/me/vocabulary/{term_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=_ME_WRITE
)
def delete_my_term(
    term_id: RowId, caller: Person,
    actor: Actor = Depends(current_actor), decision: Decision = gate("self.vocabulary.write"),
) -> None:
    with _vocab_errors():
        found = vocab.delete_term(
            caller.device.home_id, caller.user.id, term_id, before_delete=learning.block_learned
        )
    if not found:
        raise _not_found()
    _noted(actor, decision, _TERM, term_id, "deleted")


@router.get("/me/vocabulary/replacements", dependencies=[_READ, gate("self.vocabulary.read")])
def my_rules(caller: Person) -> list[dict[str, Any]]:
    return vocab.list_rules(caller.device.home_id, caller.user.id)


@router.post("/me/vocabulary/replacements", dependencies=_ME_WRITE)
def add_my_rule(
    body: RuleBody, response: Response, caller: Person,
    actor: Actor = Depends(current_actor), decision: Decision = gate("self.vocabulary.write"),
) -> dict[str, Any]:
    with _vocab_errors():
        view, created = vocab.add_rule(caller.device.home_id, caller.user.id, body.from_, body.to)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    if created:
        _noted(actor, decision, _RULE, view["id"], "added")
    return view


@router.delete(
    "/me/vocabulary/replacements/{rule_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=_ME_WRITE,
)
def delete_my_rule(
    rule_id: RowId, caller: Person,
    actor: Actor = Depends(current_actor), decision: Decision = gate("self.vocabulary.write"),
) -> None:
    with _vocab_errors():
        found = vocab.delete_rule(
            caller.device.home_id, caller.user.id, rule_id, before_delete=learning.block_learned
        )
    if not found:
        raise _not_found()
    _noted(actor, decision, _RULE, rule_id, "deleted")


def _learned_notes(actor: Actor, decision: Decision, outcome: learning.Outcome) -> None:
    """One row per entry learned or retired: kind, row id and outcome, never a text."""
    for term in outcome.terms:
        _noted(actor, decision, _TERM, term["id"], "learned")
    for rule in outcome.rules:
        _noted(actor, decision, _RULE, rule["id"], "learned")
    for rule_id in outcome.retired:
        _noted(actor, decision, _RULE, int(rule_id[1:]), "retired")


@router.post("/me/vocabulary/corrections", dependencies=_ME_WRITE)
async def learn_from_correction(
    body: CorrectionBody, caller: Person,
    actor: Actor = Depends(current_actor), decision: Decision = gate("self.vocabulary.write"),
) -> dict[str, Any]:
    """What the person's edit teaches (G2). 200 whatever happens to the learning itself: when
    nothing is learned, or learning is skipped (the device's last final was not a fogar one, the
    transcriber has no endpoint, it failed), the lists are empty. Only the request can fail: 422
    for a body that does not fit, 403 without a person or the scope, 429 `too_many_writes` past
    the write budget. `learned` carries the ids `/me/vocabulary` uses (to undo it by deleting
    the row, which also blocks that pair for 60 days); `retired` the `r<id>` (as the client sent
    them in `applied_replacements`) of the **learned** rules deleted now because the person
    undid them twice in a row — a manual rule is never deleted by undoing it, so it is never
    listed."""
    outcome = await learning.correct(
        caller.device.id, caller.device.home_id, caller.user.id, body.dictated, body.edited,
        body.applied_replacements,
    )
    if outcome != learning.NOTHING:
        await asyncio.to_thread(_learned_notes, actor, decision, outcome)
    return {
        "learned": {"terms": list(outcome.terms), "replacements": list(outcome.rules)},
        "retired": list(outcome.retired),
    }


# --- the household's -----------------------------------------------------------------------------


def _home(home_id: str, actor: Actor = Depends(current_actor)) -> str:
    """`home_id` if it is the caller's home (the machine: any home that exists); else 404, so a
    home id is never probed."""
    if actor.kind == "system":
        with Session(get_engine()) as session:
            exists = session.get(HomeRecord, home_id) is not None
    else:
        exists = actor.home_id == home_id
    if not exists:
        raise _not_found()
    return home_id


HomeId = Annotated[str, Depends(_home)]
_HOME_READ = Depends(require_scope(HOME_READ))


def _audit_in(
    actor: Actor, decision: Decision, kind: str, outcome: str
) -> Callable[[Session, int], None]:
    """The row of a household write, put in the transaction of the change (`on_change`): no row,
    no change (503 `audit_unavailable`)."""

    def write(session: Session, row_id: int) -> None:
        add_audit(
            session, actor, decision, resource_type="vocabulary", resource_id=str(row_id),
            target=kind, outcome=outcome,
        )

    return write


@router.get(
    "/homes/{home_id}/vocabulary", dependencies=[_HOME_READ, gate("home.vocabulary.read")]
)
def home_terms(home_id: HomeId) -> list[dict[str, Any]]:
    return vocab.list_terms(home_id, None)


@router.post("/homes/{home_id}/vocabulary", dependencies=[_HOME_READ])
def add_home_term(
    body: TermBody, response: Response, home_id: HomeId,
    actor: Actor = Depends(current_actor), decision: Decision = gate("home.vocabulary.write"),
) -> dict[str, Any]:
    with _vocab_errors():
        view, created = vocab.add_term(
            home_id, None, body.term, on_change=_audit_in(actor, decision, _TERM, "added")
        )
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return view


@router.delete(
    "/homes/{home_id}/vocabulary/{term_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_HOME_READ],
)
def delete_home_term(
    term_id: RowId, home_id: HomeId,
    actor: Actor = Depends(current_actor), decision: Decision = gate("home.vocabulary.write"),
) -> None:
    with _vocab_errors():
        found = vocab.delete_term(
            home_id, None, term_id, on_change=_audit_in(actor, decision, _TERM, "deleted")
        )
    if not found:
        raise _not_found()


@router.get(
    "/homes/{home_id}/vocabulary/replacements",
    dependencies=[_HOME_READ, gate("home.vocabulary.read")],
)
def home_rules(home_id: HomeId) -> list[dict[str, Any]]:
    return vocab.list_rules(home_id, None)


@router.post("/homes/{home_id}/vocabulary/replacements", dependencies=[_HOME_READ])
def add_home_rule(
    body: RuleBody, response: Response, home_id: HomeId,
    actor: Actor = Depends(current_actor), decision: Decision = gate("home.vocabulary.write"),
) -> dict[str, Any]:
    with _vocab_errors():
        view, created = vocab.add_rule(
            home_id, None, body.from_, body.to,
            on_change=_audit_in(actor, decision, _RULE, "added"),
        )
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return view


@router.delete(
    "/homes/{home_id}/vocabulary/replacements/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT, dependencies=[_HOME_READ],
)
def delete_home_rule(
    rule_id: RowId, home_id: HomeId,
    actor: Actor = Depends(current_actor), decision: Decision = gate("home.vocabulary.write"),
) -> None:
    with _vocab_errors():
        found = vocab.delete_rule(
            home_id, None, rule_id, on_change=_audit_in(actor, decision, _RULE, "deleted")
        )
    if not found:
        raise _not_found()
