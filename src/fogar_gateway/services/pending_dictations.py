"""The dictations waiting for the message they became (JGW 2026-12-15, G2 redesigned; D-V17..D-V19).

When a fogar session delivers a final, the gateway remembers it here, in memory only: the text,
whose it is, which device said it and which rules changed it. When that person sends a message
(`POST /conversations/{id}/messages`, `send` of `/ws/stream`, `/v1/chat/completions`) the
gateway takes the dictation out (`take`: one use) and pairs the two texts for the transcriber
(`services/vocabulary_learning.py`). The learning is the gateway's own, so it works for any
client that uses Fogar Transcriber, with no cooperation from it; a client that sends the
`dictation_id` back just pairs without guessing.

**Privacy: the dictation is personal data.** It lives only in this process's memory, at most
`TTL_S` (10 minutes, counted from when the dictation began: joining a final never extends it) or
until the message that takes it; it is never written to disk or to a log,
and a restart forgets every one. Bounded: `MAX_PENDING` dictations, `MAX_BYTES` of text each
(past it the joined finals start over with just the newest one when it fits; a single final that
does not is kept only as «too long»: nothing is learned from it, D-V19).

Matching, with no text logic: with a `dictation_id` the dictation must be this person's (any of
their devices) and unexpired, else there is none; without one, only the latest dictation of the
**same device**. Several finals in a row from one device (a long take) are joined until the
message is sent, as long as the first has not outlived the TTL (a final after it starts a new one).
"""

from __future__ import annotations

import re
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Final

from fogar_gateway.models.schemas import Client

TTL_S: Final = 600.0
MAX_PENDING: Final = 2048
MAX_BYTES: Final = 2048  # the transcriber's own limit per text (D-V19)
MAX_APPLIED: Final = 50
DICTATION_ID_MAX: Final = 64
# What a client may send back (ours are `token_urlsafe`): anything else is ignored.
DICTATION_ID: Final = re.compile(rf"[A-Za-z0-9_-]{{1,{DICTATION_ID_MAX}}}")


def size(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))


@dataclass
class Pending:
    id: str
    home_id: str
    user_id: str
    device_id: str
    text: str  # "" once too long
    too_long: bool
    applied: tuple[str, ...]
    started: float  # when the dictation began: the TTL counts from here, joining never extends it


@dataclass
class PendingDictations:
    """Per process (`app.state.vocabulary_pairing`). `clock` is replaced in tests."""

    clock: Callable[[], float] = time.monotonic
    _by_id: OrderedDict[str, Pending] = field(default_factory=OrderedDict)
    _by_device: dict[str, str] = field(default_factory=dict)

    def note(self, client: Client, text: str, applied: Iterable[str] = ()) -> str | None:
        """A final of `client` reached its person: join it to the device's open dictation or
        start one. Its `dictation_id`; None for a device with no person (the household's:
        nobody to learn for) or an empty text."""
        user_id = client.user_id
        text = text.strip()
        if not user_id or not text:
            return None
        now = self.clock()
        self._expire(now)
        current = self._by_device.get(client.id)
        pending = self._by_id.get(current) if current else None
        if pending is None or pending.user_id != user_id:  # none open, or the device changed hands
            pending = Pending(
                secrets.token_urlsafe(12), client.home_id, user_id, client.id, "", False, (), now
            )
            self._by_id[pending.id] = pending
            self._by_device[client.id] = pending.id
        joined = f"{pending.text} {text}" if pending.text else text
        if size(joined) <= MAX_BYTES:
            pending.text, pending.too_long = joined, False
            pending.applied = tuple(dict.fromkeys((*pending.applied, *applied)))[:MAX_APPLIED]
        elif size(text) <= MAX_BYTES:
            # The take outgrew the limit: what came before is dropped and the newest final
            # stands alone, so a long take never swallows the ones after it.
            pending.text, pending.too_long = text, False
            pending.applied = tuple(dict.fromkeys(applied))[:MAX_APPLIED]
            pending.started = now  # a new dictation: what came before is gone
            self._by_id.move_to_end(pending.id)  # `_by_id` is ordered by `started`
        else:
            pending.text, pending.too_long = "", True  # this final alone is over the limit
            pending.applied = ()
        while len(self._by_id) > MAX_PENDING:
            self._drop(next(iter(self._by_id)))
        return pending.id

    def take(self, client: Client, dictation_id: str | None = None) -> Pending | None:
        """The dictation this message of `client` answers, removed (one use), or None.
        With an id: it must be the same person's and unexpired, nothing else is tried. Without:
        the latest of this very device."""
        self._expire(self.clock())
        if dictation_id is not None:
            pending = self._by_id.get(dictation_id)
            if pending is None or pending.user_id != client.user_id or pending.home_id != client.home_id:
                return None
        else:
            current = self._by_device.get(client.id)
            pending = self._by_id.get(current) if current else None
            if pending is None or pending.user_id != client.user_id:
                return None
        self._drop(pending.id)
        return pending

    def forget(self, device_id: str | None = None, user_id: str | None = None) -> None:
        """Drops every dictation of that device or of that person (a device retired, deactivated
        or re-keyed; a person deactivated or deleted): nothing of theirs waits any longer."""
        for pending in list(self._by_id.values()):
            if pending.device_id == device_id or pending.user_id == user_id:
                self._drop(pending.id)

    def reset(self) -> None:
        self._by_id.clear()
        self._by_device.clear()

    def __len__(self) -> int:
        return len(self._by_id)

    def _expire(self, now: float) -> None:
        # Oldest first: `_by_id` is ordered by when each dictation started.
        while self._by_id:
            oldest = next(iter(self._by_id.values()))
            if now - oldest.started <= TTL_S:
                break
            self._drop(oldest.id)

    def _drop(self, dictation_id: str) -> None:
        pending = self._by_id.pop(dictation_id, None)
        if pending is not None and self._by_device.get(pending.device_id) == dictation_id:
            del self._by_device[pending.device_id]
