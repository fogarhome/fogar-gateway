"""fogar-transcriber's `POST /v1/vocabulary/candidates` (JGW 2026-12-15, G2).

Given what the person saw (`dictated`), what they finally sent (`edited`) and the rules behind
that final, the transcriber says which changes sound like a mis-heard word (`candidates`) and
which applied rules the person reverted (`undone`). It is stateless: counting and learning are
the gateway's (D-V10, `services/vocabulary_learning.py`).

**Privacy: every text here is personal data.** The two texts, the rules and the candidates are
never logged, and the bearer token is a `SecretStr` read at the call and only put in the header.
A failure logs only the status code or the exception type. The answer is validated strictly (its
size, every candidate's shape and text); whatever is malformed is dropped, unknown fields are
ignored. Any failure is `None`: learning is best-effort and never breaks a send.

The endpoint is off by default on the transcriber (404); that is remembered for
`UNSUPPORTED_TTL_S`, so a transcriber without it is not asked again on every message.

The call is plain `http://`, like the WebSocket to the same host (`TRANSCRIBER_WS_URL`): the
transcriber is expected on the loopback or the LAN, never across the internet. One shared
client (`trust_env=False`, closed in the lifespan teardown).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final

import httpx

from fogar_gateway.core.config import settings
from fogar_gateway.services import vocabulary as vocab

logger = logging.getLogger(__name__)

PATH: Final = "/v1/vocabulary/candidates"
TIMEOUT_S: Final = 3.0
UNSUPPORTED_TTL_S: Final = 600.0
MAX_TEXT_BYTES: Final = 2048  # `dictated` and `edited`, the transcriber's own limit
MAX_APPLIED: Final = 10  # rules sent
MAX_CANDIDATES: Final = 10
MAX_WORDS: Final = 3  # per side: a mis-heard word or short phrase, not a sentence
MAX_RESPONSE_BYTES: Final = 64 * 1024
_RULE_ID_MAX = 64
_KINDS: Final = ("vocabulary", "replacement")


@dataclass(frozen=True)
class Candidate:
    kind: str  # "vocabulary" | "replacement"
    heard: str
    term: str
    # The transcriber also sends a `confidence`: how alike the two sound, not how sure Whisper
    # was, so it says nothing about whether the word was mis-heard. It is ignored (a missing or
    # odd one drops nothing); the first-time learning of D-V9 will come from a separate
    # `low_confidence` flag (transcriber T3).


@dataclass(frozen=True)
class Answer:
    candidates: tuple[Candidate, ...]
    undone: tuple[str, ...]  # ids of the `applied` rules the person reverted


def _candidate(raw: Any) -> Candidate | None:
    """A candidate that fits what the gateway can store, else None. The same cleaning as a typed
    word: `term` up to 40 bytes for a vocabulary term, 60 for a rule's `from`/`to`."""
    if not isinstance(raw, dict) or raw.get("kind") not in _KINDS:
        return None
    limit = vocab.TERM_MAX_BYTES if raw["kind"] == "vocabulary" else vocab.RULE_MAX_BYTES
    try:
        heard = vocab.clean(raw.get("heard"), limit)
        term = vocab.clean(raw.get("term"), limit)
    except vocab.InvalidText:
        return None
    if vocab.key_of(heard) == vocab.key_of(term):
        return None
    if len(heard.split()) > MAX_WORDS or len(term.split()) > MAX_WORDS:
        return None  # a transcriber must not smuggle a whole sentence in as a «word»
    return Candidate(raw["kind"], heard, term)


def parse(body: bytes) -> Answer | None:
    """The validated answer, or None when the body is not the contract's JSON object."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):  # not JSON / nested deeper than the parser allows
        return None
    if not isinstance(data, dict):
        return None
    raw_candidates = data.get("candidates")
    candidates = [
        c for raw in (raw_candidates if isinstance(raw_candidates, list) else [])[:MAX_CANDIDATES]
        if (c := _candidate(raw)) is not None
    ]
    raw_undone = data.get("undone")
    undone = [
        i for i in (raw_undone if isinstance(raw_undone, list) else [])[:MAX_APPLIED]
        if isinstance(i, str) and 0 < len(i) <= _RULE_ID_MAX
    ]
    return Answer(tuple(candidates), tuple(undone))


class CandidatesClient:
    """Asks the transcriber. One per process (`client`); `clock` is replaced in tests."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._unsupported_until = 0.0
        self._http: httpx.AsyncClient | None = None

    def _session(self) -> httpx.AsyncClient:
        """The one shared HTTP client, created on first use (not per call: no connection set-up on
        every correction) and closed by `aclose` in the lifespan teardown. `trust_env=False`: the
        transcriber is on the loopback or the LAN, so `HTTP(S)_PROXY`, `NO_PROXY` and `.netrc`
        of the environment must never route the person's texts or the bearer token elsewhere."""
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=TIMEOUT_S, trust_env=False)
        return self._http

    async def aclose(self) -> None:
        http, self._http = self._http, None
        if http is not None:
            await http.aclose()

    @property
    def unsupported(self) -> bool:
        """The transcriber answered 404 within the last `UNSUPPORTED_TTL_S`."""
        return self._clock() < self._unsupported_until

    def reset(self) -> None:
        """For tests: forgets the 404 and the shared client (without closing it)."""
        self._unsupported_until = 0.0
        self._http = None

    async def fetch(
        self, dictated: str, edited: str, applied: Sequence[tuple[str, str, str]]
    ) -> Answer | None:
        """`applied` is `(id, from, to)` of at most `MAX_APPLIED` rules. None on any failure
        (timeout, connection, status other than 200, answer over the cap or not the contract)."""
        if self.unsupported:
            return None
        body = {
            "dictated": dictated, "edited": edited,
            "applied": [{"id": i, "from": f, "to": t} for i, f, t in applied[:MAX_APPLIED]],
        }
        headers = {}
        if token := settings.TRANSCRIBER_TOKEN.get_secret_value():
            headers["Authorization"] = f"Bearer {token}"
        url = f"http://{settings.TRANSCRIBER_WS_URL}{PATH}"
        try:
            async with (
                asyncio.timeout(TIMEOUT_S),
                self._session().stream("POST", url, json=body, headers=headers) as response,
            ):
                if response.status_code != 200:
                    self._rejected(response.status_code)
                    return None
                buf = bytearray()
                async for chunk in response.aiter_bytes():
                    buf += chunk
                    if len(buf) > MAX_RESPONSE_BYTES:
                        logger.warning("vocabulary candidates: answer over the cap")
                        return None
        except Exception as e:  # noqa: BLE001 — boundary: the transcriber is best-effort
            # The type only: an httpx error's text can hold the URL, never the texts, but the
            # rule here is that nothing of this call is logged but its outcome.
            logger.warning("vocabulary candidates: request failed (%s)", type(e).__name__)
            return None
        answer = parse(bytes(buf))
        if answer is None:
            logger.warning("vocabulary candidates: answer is not the expected JSON object")
        return answer

    def _rejected(self, status: int) -> None:
        if status == 404:  # `ENABLE_VOCABULARY_API` is off: do not ask again for a while
            self._unsupported_until = self._clock() + UNSUPPORTED_TTL_S
            logger.info("vocabulary candidates: the transcriber has the endpoint off (404)")
        else:
            logger.warning("vocabulary candidates: the transcriber answered %d", status)


client = CandidatesClient()
