"""Approvals in the chat (chat UI piece 2, 2026-12-07): bridge to OpenClaw's own.

An approval is **only ever created by code**, never by the agent: here, by OpenClaw when a command
(`exec.approval.requested`) or a plugin (`plugin.approval.requested`) asks for one. The gateway:

- keeps only those from sessions that are Fogar conversations (`ConversationIndex`); the rest do
  not exist for the devices;
- gives them **its own** id (OpenClaw's never leaves) and delivers them through the conversation
  channel (`approval_requested`: reaches whoever has it open via `/ws/stream` and `/events`) or
  they are picked up when opening it (`pending_for`);
- on answering (`resolve`, from `POST /approvals/{id}`, which already decided with `authorize`
  whether the caller may) calls `exec.approval.resolve` / `plugin.approval.resolve`
  (`allow-once` or `deny`); the first answer wins, also if answered from OpenClaw
  (`*.approval.resolved`): either way `approval_resolved` goes out and it disappears;
- expires when OpenClaw says so (`expiresAtMs`), with no deadline of its own.

What is shown (command, title, description) comes from OpenClaw and is cleaned (`clean_display`)
and truncated. It lives in memory: after a restart or reconnect, `backfill` asks again for the
pending ones (`exec.approval.list`, `plugin.approval.list`), as OpenClaw recommends. Neither
commands nor titles go to the logs: ids, kind and outcome.
"""

import asyncio
import logging
import re
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from fogar_gateway.services.authz import Actor
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from fogar_gateway.services.openclaw.failures import ORCHESTRATOR_ERROR
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.text import clean_display

logger = logging.getLogger(__name__)

Kind = Literal["exec", "plugin"]
Answer = Literal["approve", "deny"]
Risk = Literal["normal", "high"]

KINDS: dict[str, Kind] = {
    "exec.approval.requested": "exec", "plugin.approval.requested": "plugin",
}
RESOLVED_EVENTS = frozenset({"exec.approval.resolved", "plugin.approval.resolved"})
EVENTS = frozenset(KINDS) | RESOLVED_EVENTS
RESOLVE_METHOD: dict[Kind, str] = {"exec": "exec.approval.resolve", "plugin": "plugin.approval.resolve"}
LIST_METHOD: dict[Kind, str] = {"exec": "exec.approval.list", "plugin": "plugin.approval.list"}
_TO_OPENCLAW: dict[Answer, str] = {"approve": "allow-once", "deny": "deny"}
_FROM_OPENCLAW = {"allow-once": "approved", "allow-always": "approved", "deny": "denied"}
# A plugin's severities in OpenClaw: `info`, `warning` (the default) and `critical`. Fails closed:
# only `info` and `warning` leave the approval at `operate`; any other (or none) is high risk
# (Sito's decision, 2026-12-07).
_LOW_SEVERITY = frozenset({"info", "warning"})
_BLANKS = re.compile(r"\s+")

TITLE_MAX = 120
SUMMARY_MAX = 500
MAX_PENDING = 64  # per gateway: anything beyond stays in OpenClaw (its Control UI)
MAX_PER_CONVERSATION = 8  # one conversation cannot use up the slots of the others
# Nor one requester with many conversations (`requester`); also its grants. Reaching it is like
# reaching `MAX_PENDING`: the new one is only visible in OpenClaw.
MAX_PER_REQUESTER = 16
MAX_EXPIRY_S = 24 * 3600  # a later expiry is not OpenClaw's: dropped
_RECENT = 256  # already-resolved ids remembered to answer 409 instead of 404
REQUEST_TIMEOUT_S = 10.0

# A sensitive tool of the Fogar plugin waits for a native plugin approval (`fogar-openclaw`
# ≥ 0.5.0). Once approved, its call may run once, as whoever approved it, within `GRANT_TTL_MS`.
# OpenClaw stamps `pluginId` from the plugin's signed identity, so it cannot be forged.
FOGAR_PLUGIN_ID = "fogar"
GRANT_TTL_MS = 30_000
MAX_GRANTS = 64
# OpenClaw may resume the tool (and the plugin hand over the call) before the gateway hears the
# approval was resolved: a call waits this long for a pending approval of its own to close.
GRANT_WAIT_S = 3.0
_GRANT_POLL_S = 0.05
# Approved in OpenClaw's Control UI, not in Fogar: whoever has operator access to OpenClaw is root
# for Fogar (Sito's decision, 2026-12-07), so it counts as the machine. Audited by its trace id.
OPENCLAW_ACTOR = Actor("system", "owner", None, None, None, frozenset(), "http", "openclaw-approval")
OPENCLAW_BY = "OpenClaw"  # user-facing: «Aprobado por OpenClaw»


class _Index(Protocol):
    def get(self, session_key: str) -> Conversation | None: ...


class _Channel(Protocol):
    def publish_approval(self, payload: dict) -> None: ...


class _Channels(Protocol):
    def get(self, session_key: str) -> Any: ...


Request = Callable[[str, dict, float], Awaitable[dict]]


class ApprovalError(Exception):
    """An answer that is not applied: `code` goes to the API as is (`already_resolved`,
    `orchestrator_unavailable`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(eq=False)
class Approval:
    id: str  # the gateway's: the only one devices see
    kind: Kind
    source_id: str = field(repr=False)  # OpenClaw's
    conversation: Conversation
    title: str
    summary: str
    risk: Risk
    expires_at_ms: int
    # The agent's tool call it guards (Fogar plugin approvals only): approving it grants that call
    # of that tool.
    tool_call_id: str | None = field(default=None, repr=False)
    tool_name: str | None = field(default=None, repr=False)
    answering: bool = False
    # The gateway's last answer that did not come back (timeout): if OpenClaw later reports that
    # same decision, it was this person's, not OpenClaw's.
    tried: tuple[str, str | None, Actor | None] | None = field(default=None, repr=False)
    # What arrived while answering (expiry or an answer from OpenClaw): applied if the gateway's
    # answer does not reach OpenClaw.
    deferred: str | None = None
    _timer: asyncio.TimerHandle | None = field(default=None, repr=False)

    @property
    def level(self) -> str:
        """The `authorize` level of whoever answers: `sensitive` (admin or owner) if high risk
        (`parse`), otherwise `operate` (the person in the conversation)."""
        return "sensitive" if self.risk == "high" else "operate"

    def requested(self) -> dict[str, Any]:
        return {
            "type": "approval_requested",
            "id": self.id,
            "conversation": self.conversation.id,
            "kind": self.kind,
            "title": self.title,
            "summary": self.summary,
            "risk": self.risk,
            "expires_at": datetime.fromtimestamp(self.expires_at_ms / 1000, UTC).isoformat(),
        }


def requester(conversation: Conversation) -> str:
    """Who an approval counts against: the person of a private conversation; in a household one,
    the device that opened it (a device without a person counts as itself)."""
    owner = conversation.owner_user_id
    return f"person:{owner}" if owner is not None else f"device:{conversation.client_id}"


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def parse(kind: Kind, payload: dict) -> dict[str, Any] | None:
    """What the gateway uses from a `*.approval.requested` (OpenClaw 2026.12.1 shape), already
    cleaned; None if it does not have the expected shape."""
    source_id = _str(payload.get("id"))
    request = payload.get("request")
    expires = payload.get("expiresAtMs")
    if (
        source_id is None or not isinstance(request, dict)
        or not isinstance(expires, int) or isinstance(expires, bool)
    ):
        return None
    session_key = _str(request.get("sessionKey"))
    if session_key is None:
        return None
    if kind == "exec":
        command = _str(request.get("command"))
        if command is None:
            return None
        title = "Ejecutar un comando"  # user-facing (es)
        # On one line, no repeated blanks: so line breaks or spaces cannot hide the rest.
        full = _BLANKS.sub(" ", clean_display(command, len(command) + 1))
        summary = clean_display(full, SUMMARY_MAX)
        # A command on OpenClaw's machine is always high risk: an admin or owner approves it
        # (Sito's decision, 2026-12-07). `warningText` is no signal: it holds execution warnings.
        risk: Risk = "high"
    else:
        plugin_title = _str(request.get("title"))
        if plugin_title is None:
            return None
        title = clean_display(plugin_title, TITLE_MAX)
        summary = clean_display(_str(request.get("description")) or "", SUMMARY_MAX, one_line=False)
        severity = request.get("severity")
        risk = "normal" if isinstance(severity, str) and severity.lower() in _LOW_SEVERITY else "high"
    tool_call_id = tool_name = None
    if kind == "plugin" and request.get("pluginId") == FOGAR_PLUGIN_ID:
        tool_call_id = _str(request.get("toolCallId"))
        tool_name = _str(request.get("toolName"))
        if tool_call_id is None or tool_name is None:
            tool_call_id = tool_name = None  # nothing to grant without both
    return {
        "source_id": source_id, "session_key": session_key.lower(), "title": title,
        "summary": summary, "risk": risk, "expires_at_ms": expires, "tool_call_id": tool_call_id,
        "tool_name": tool_name,
    }


class Approvals:
    def __init__(
        self,
        index: _Index,
        channels: _Channels,
        request: Request,
        *,
        now_ms: Callable[[], int] = lambda: int(datetime.now(UTC).timestamp() * 1000),
    ) -> None:
        self._index = index
        self._channels = channels
        self._request = request
        self._now_ms = now_ms
        self._by_id: dict[str, Approval] = {}
        self._by_source: dict[tuple[Kind, str], Approval] = {}
        self._resolved: OrderedDict[str, Conversation] = OrderedDict()
        # (session_key, tool_call_id) → (who approved, tool name, expiry in ms, `requester`). One use each.
        self._grants: OrderedDict[tuple[str, str], tuple[Actor, str, int, str]] = OrderedDict()

    # --- from OpenClaw ----------------------------------------------------------------------

    def on_event(self, event: str, payload: dict) -> None:
        """From the dispatcher (synchronous: awaits nothing). Never raises."""
        try:
            kind = KINDS.get(event)
            if kind is not None:
                self._requested(kind, payload)
            elif event in RESOLVED_EVENTS:
                self._remote_resolved("exec" if event.startswith("exec.") else "plugin", payload)
        except Exception as e:  # noqa: BLE001 — OpenClaw boundary: an odd event breaks nothing
            logger.warning("approvals: event %s dropped (%s)", event, describe_error(e))

    def _requested(self, kind: Kind, payload: dict) -> None:
        fields = parse(kind, payload)
        if fields is None:
            logger.info("approvals: %s.approval.requested has an unexpected shape: dropped", kind)
            return
        if (kind, fields["source_id"]) in self._by_source:
            return  # duplicate (the backfill and the live event cross)
        conversation = self._index.get(fields["session_key"])
        if conversation is None:
            logger.debug("approvals: %s from a session that is not Fogar's: ignored", kind)
            return
        delay_s = (fields["expires_at_ms"] - self._now_ms()) / 1000
        if delay_s <= 0 or delay_s > MAX_EXPIRY_S:
            return
        who = requester(conversation)
        if (
            len(self._by_id) >= MAX_PENDING
            or len(self.pending_for(conversation.id)) >= MAX_PER_CONVERSATION
            or sum(requester(a.conversation) == who for a in self._by_id.values()) >= MAX_PER_REQUESTER
        ):
            logger.warning("approvals: too many pending: the new one is only visible in OpenClaw")
            return
        approval = Approval(
            id=uuid.uuid4().hex, kind=kind, source_id=fields["source_id"],
            conversation=conversation, title=fields["title"], summary=fields["summary"],
            risk=fields["risk"], expires_at_ms=fields["expires_at_ms"],
            tool_call_id=fields["tool_call_id"], tool_name=fields["tool_name"],
        )
        approval._timer = asyncio.get_running_loop().call_later(delay_s, self._expire, approval)
        self._by_id[approval.id] = approval
        self._by_source[(kind, approval.source_id)] = approval
        logger.info(
            "approvals: requested id=%s kind=%s conversation=%s risk=%s",
            approval.id, kind, conversation.id, approval.risk,
        )
        self._publish(approval, approval.requested())

    def _remote_resolved(self, kind: Kind, payload: dict) -> None:
        source_id = _str(payload.get("id"))
        approval = self._by_source.get((kind, source_id)) if source_id is not None else None
        if approval is None:
            return  # not ours
        decision = _FROM_OPENCLAW.get(payload.get("decision"), "resolved")  # type: ignore[arg-type]
        if approval.answering:
            approval.deferred = decision  # if the gateway's answer fails, this one won
            return
        tried = approval.tried
        if tried is not None and tried[0] == decision:
            # The gateway's answer that timed out did reach OpenClaw: it was that person's.
            self._finish(approval, decision, tried[1], tried[2])
            return
        self._finish(approval, decision, OPENCLAW_BY if decision == "approved" else None)

    async def backfill(self) -> None:
        """The ones pending from before connecting (on start and on reconnect). With a kind's
        list in hand, those of that kind no longer in OpenClaw are closed (their `*.resolved`
        was lost in the cut)."""
        for kind, method in LIST_METHOD.items():
            try:
                result = await self._request(method, {}, REQUEST_TIMEOUT_S)
            except Exception as e:  # noqa: BLE001 — boundary: no list, only the live ones
                logger.info("approvals: %s unavailable (%s)", method, describe_error(e))
                continue
            items = result.get("approvals") if isinstance(result, dict) else result
            if not isinstance(items, list):
                continue
            live = {i.get("id") for i in items if isinstance(i, dict)}
            for (k, source_id), approval in list(self._by_source.items()):
                if k == kind and source_id not in live and not approval.answering:
                    self._finish(approval, "resolved", None)
            for item in items:
                if isinstance(item, dict):
                    self._requested(kind, item)

    # --- from the devices -----------------------------------------------------------------

    def get(self, approval_id: str) -> Approval | None:
        return self._by_id.get(approval_id)

    def recently_resolved(self, approval_id: str) -> Conversation | None:
        """The conversation of one closed a short while ago (for a 409 instead of a 404)."""
        return self._resolved.get(approval_id)

    def pending(self) -> list[Approval]:
        """All pending ones, the one that expires first on top (at most `MAX_PENDING`): a backfill
        after a reconnect can hand over an older one later, so arrival order says nothing. A tie keeps
        arrival order."""
        return sorted(self._by_id.values(), key=lambda a: a.expires_at_ms)

    def pending_for(self, conversation_id: str) -> list[Approval]:
        return [a for a in self._by_id.values() if a.conversation.id == conversation_id]

    def take_grant(
        self, session_key: str | None, tool_call_id: str | None, tool: str | None,
    ) -> Actor | None:
        """Who approved that call of that tool, once: the grant is consumed. None if there is none,
        it is for another tool or it expired (`GRANT_TTL_MS`)."""
        if session_key is None or tool_call_id is None or tool is None:
            return None
        found = self._grants.pop((session_key.lower(), tool_call_id), None)
        if found is None or found[1] != tool or found[2] < self._now_ms():
            return None
        return found[0]

    async def wait_grant(
        self, session_key: str | None, tool_call_id: str | None, tool: str | None,
    ) -> Actor | None:
        """`take_grant`, waiting up to `GRANT_WAIT_S` while an approval of that very call is
        still open here (OpenClaw can hand over the call before the gateway hears it closed)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + GRANT_WAIT_S
        while True:
            actor = self.take_grant(session_key, tool_call_id, tool)
            if actor is not None or loop.time() >= deadline or not self._guarding(
                session_key, tool_call_id
            ):
                return actor
            await asyncio.sleep(_GRANT_POLL_S)

    def _guarding(self, session_key: str | None, tool_call_id: str | None) -> bool:
        if session_key is None or tool_call_id is None:
            return False
        key = session_key.lower()
        return any(
            a.tool_call_id == tool_call_id and a.conversation.session_key.lower() == key
            for a in self._by_id.values()
        )

    def close_conversation(self, conversation: Conversation) -> None:
        """The conversation is being deleted: its pending ones close and its grants are dropped.
        Before its channel closes: that is where devices hear of it."""
        for approval in self.pending_for(conversation.id):
            self._finish(approval, "resolved", None)
        for key in [k for k in self._grants if k[0] == conversation.session_key.lower()]:
            del self._grants[key]

    def waiting(self, session_key: str) -> bool:
        """Whether that conversation has a pending one: its turn does not expire
        (`ChannelHub.approval_waiting`)."""
        return any(a.conversation.session_key == session_key for a in self._by_id.values())

    async def resolve(
        self, approval: Approval, answer: Answer, by: str | None, actor: Actor | None = None,
    ) -> str:
        """Answers in OpenClaw and closes the approval for everyone. The caller already checked
        permissions; `actor` (who answers) is who a Fogar tool call it guards will run as. `ApprovalError`: `already_resolved` (another answer, OpenClaw or the expiry
        won) or `orchestrator_unavailable` (could not answer: still pending)."""
        if approval.answering or self._by_id.get(approval.id) is not approval:
            raise ApprovalError("already_resolved")
        approval.answering = True
        approval.tried = None
        try:
            await self._request(
                RESOLVE_METHOD[approval.kind],
                {"id": approval.source_id, "decision": _TO_OPENCLAW[answer]},
                REQUEST_TIMEOUT_S,
            )
        except asyncio.CancelledError:
            # Unknown whether it arrived: still pending (or apply whatever arrived meanwhile).
            approval.answering = False
            if approval.deferred is not None:
                self._finish(approval, approval.deferred, self._deferred_by(approval))
            raise
        except Exception as e:  # noqa: BLE001 — OpenClaw boundary
            # Rejected: only treated as closed if OpenClaw no longer has it pending.
            gone = _rejected(e) and not await self._still_pending(approval)
            approval.answering = False
            if approval.deferred is not None or gone:
                self._finish(approval, approval.deferred or "resolved", self._deferred_by(approval))
                raise ApprovalError("already_resolved") from None
            logger.warning("approvals: could not answer id=%s (%s)", approval.id, describe_error(e))
            approval.tried = ("approved" if answer == "approve" else "denied", by, actor)
            raise ApprovalError("orchestrator_unavailable") from None
        decision = "approved" if answer == "approve" else "denied"
        self._finish(approval, decision, by, actor)
        return decision

    # --- internal ---------------------------------------------------------------------------

    def _expire(self, approval: Approval) -> None:
        if approval.answering:
            approval.deferred = "expired"  # if the answer reaches OpenClaw, it wins
            return
        self._finish(approval, "expired", None)

    async def _still_pending(self, approval: Approval) -> bool:
        """Whether OpenClaw still has it pending (when in doubt, yes: never close blindly)."""
        try:
            result = await self._request(LIST_METHOD[approval.kind], {}, REQUEST_TIMEOUT_S)
        except Exception:  # noqa: BLE001 — OpenClaw boundary
            return True
        items = result.get("approvals") if isinstance(result, dict) else result
        if not isinstance(items, list):
            return True
        return any(isinstance(i, dict) and i.get("id") == approval.source_id for i in items)

    @staticmethod
    def _deferred_by(approval: Approval) -> str | None:
        return OPENCLAW_BY if approval.deferred == "approved" else None

    def _grant(self, approval: Approval, actor: Actor) -> None:
        now = self._now_ms()
        for key, (_, _tool, expires, _who) in list(self._grants.items()):
            if expires < now:
                del self._grants[key]
        who = requester(approval.conversation)
        key = (approval.conversation.session_key.lower(), approval.tool_call_id or "")
        self._grants.pop(key, None)
        # Past its own limit, its oldest goes, not someone else's.
        mine = [k for k, grant in self._grants.items() if grant[3] == who]
        for old in mine[: max(0, len(mine) - MAX_PER_REQUESTER + 1)]:
            del self._grants[old]
        self._grants[key] = (actor, approval.tool_name or "", now + GRANT_TTL_MS, who)
        while len(self._grants) > MAX_GRANTS:
            self._grants.popitem(last=False)

    def _finish(
        self, approval: Approval, decision: str, by: str | None, actor: Actor | None = None,
    ) -> None:
        """Closes it for everyone. An approved Fogar tool call is granted to `actor` (who answered
        in Fogar) or, approved in OpenClaw, to `OPENCLAW_ACTOR`."""
        if self._by_id.pop(approval.id, None) is None:
            return
        self._by_source.pop((approval.kind, approval.source_id), None)
        if approval._timer is not None:
            approval._timer.cancel()
        if decision == "approved" and approval.tool_call_id is not None and approval.tool_name:
            self._grant(approval, actor or OPENCLAW_ACTOR)
        self._resolved[approval.id] = approval.conversation
        while len(self._resolved) > _RECENT:
            self._resolved.popitem(last=False)
        logger.info("approvals: closed id=%s decision=%s", approval.id, decision)
        self._publish(approval, {
            "type": "approval_resolved",
            "id": approval.id,
            "conversation": approval.conversation.id,
            "decision": decision,
            "by": by,
        })

    def _publish(self, approval: Approval, payload: dict) -> None:
        channel = self._channels.get(approval.conversation.session_key)
        if channel is not None:
            channel.publish_approval(payload)


def _rejected(error: Exception) -> bool:
    """OpenClaw rejected the answer (`orchestrator_error`, not an outage): it may no longer be
    pending ("unknown or expired approval id") or may not accept the decision."""
    return isinstance(error, OrchestratorRequestError) and str(error) == ORCHESTRATOR_ERROR
