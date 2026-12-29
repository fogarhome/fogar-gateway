"""OpenClaw approvals bridge (`services/approvals.py`), with a fake OpenClaw and a fake channel."""

import asyncio
import copy
import json
from pathlib import Path

import pytest

from fogar_gateway.services.approvals import (
    GRANT_TTL_MS,
    MAX_GRANTS,
    MAX_PENDING,
    MAX_PER_CONVERSATION,
    MAX_PER_REQUESTER,
    OPENCLAW_ACTOR,
    OPENCLAW_BY,
    SUMMARY_MAX,
    ApprovalError,
    Approvals,
    parse,
)
from fogar_gateway.services.authz import Actor
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.openclaw.client import (
    APPROVAL_METHODS,
    PLUGIN_METHODS,
    OrchestratorRequestError,
)
from fogar_gateway.services.openclaw.dispatcher import APPROVAL_EVENTS, FrameDispatcher
from fogar_gateway.services.openclaw.failures import ORCHESTRATOR_ERROR
from fogar_gateway.services.openclaw.registry import TurnRegistry

FIX = json.loads((Path(__file__).parents[1] / "fixtures/openclaw_approvals.json").read_text("utf-8"))
CONV = Conversation("conv-1", "dev-1", "main", "agent:main:fogar:conv-1", "created", owner_user_id="u1")
EXPIRES = 1796650120000  # the fixture's `expiresAtMs`


def fixture(name: str) -> dict:
    return copy.deepcopy(FIX[name])


class Index:
    def get(self, session_key: str) -> Conversation | None:
        if session_key == CONV.session_key:
            return CONV
        if session_key.startswith("agent:main:fogar:"):
            # «quien~n»: la n-ésima de la persona `u…` (privada) o del aparato del hogar `quien`.
            conversation = session_key.rsplit(":", 1)[1]
            who = conversation.split("~", 1)[0] if "~" in conversation else "dev-1"
            owner = who if who.startswith("u") else None
            device = "dev-1" if owner is not None else who
            return Conversation(conversation, device, "main", session_key, "created", owner_user_id=owner)
        return None


class Channel:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    def publish_approval(self, payload: dict) -> None:
        self.sent.append(payload)


class Channels:
    def __init__(self) -> None:
        self.channel = Channel()

    def get(self, session_key: str) -> Channel | None:
        return self.channel if session_key == CONV.session_key else None


class OpenClaw:
    def __init__(
        self, fail: Exception | None = None, lists: dict | None = None, *, only_resolve: bool = False,
    ) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.fail = fail
        self.lists = lists or {}
        self.only_resolve = only_resolve  # `fail` only when answering; the lists respond

    async def request(self, method: str, params: dict, timeout: float = 10.0) -> dict:
        self.calls.append((method, params))
        if self.fail is not None and (not self.only_resolve or method.endswith(".resolve")):
            raise self.fail
        return self.lists.get(method, {})


def make(openclaw: OpenClaw | None = None, now_ms: int = 1796650000000):
    channels, oc = Channels(), openclaw or OpenClaw()
    return Approvals(Index(), channels, oc.request, now_ms=lambda: now_ms), channels.channel, oc


async def test_exec_request_reaches_the_conversation_with_our_id():
    approvals, channel, _ = make()
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    [sent] = channel.sent
    assert sent["type"] == "approval_requested" and sent["conversation"] == "conv-1"
    assert sent["kind"] == "exec" and sent["risk"] == "high"  # a command, always
    assert sent["summary"] == "gh pr merge 517 --squash"
    assert sent["id"] != "oc-exec-1" and "oc-exec-1" not in json.dumps(sent)  # OpenClaw's id never leaves
    assert approvals.pending_for("conv-1")[0].level == "sensitive"
    assert approvals.waiting(CONV.session_key)


async def test_plugin_high_severity_needs_an_admin():
    approvals, channel, _ = make()
    approvals.on_event("plugin.approval.requested", fixture("plugin_requested"))
    [sent] = channel.sent
    assert sent["title"] == "Enviar un correo" and sent["risk"] == "high"
    assert approvals.pending_for("conv-1")[0].level == "sensitive"


async def test_command_is_cleaned_and_cut():
    payload = fixture("exec_requested")
    payload["request"]["command"] = "rm‮ -rf /\x07" + "x" * 2000
    fields = parse("exec", payload)
    assert fields is not None
    assert "‮" not in fields["summary"] and "\x07" not in fields["summary"]
    assert len(fields["summary"]) == SUMMARY_MAX


async def test_blanks_cannot_hide_the_rest_of_a_command():
    payload = fixture("exec_requested")
    payload["request"]["command"] = "ls" + "\n" * 40 + " " * 500 + "; rm -rf ~"
    fields = parse("exec", payload)
    assert fields is not None and fields["summary"] == "ls ; rm -rf ~"


@pytest.mark.parametrize(
    ("severity", "risk"),
    [("info", "normal"), ("Warning", "normal"), ("critical", "high"), ("high", "high"),
     ("low", "high"), (None, "high"), (["info"], "high")],
)
async def test_plugin_severity_fails_closed(severity, risk):
    payload = fixture("plugin_requested")
    payload["request"]["severity"] = severity
    assert parse("plugin", payload)["risk"] == risk  # type: ignore[index]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.pop("id"),
        lambda p: p.pop("request"),
        lambda p: p.__setitem__("expiresAtMs", "tomorrow"),
        lambda p: p.__setitem__("expiresAtMs", True),
        lambda p: p.__setitem__("expiresAtMs", 10**17),  # more than a day: not OpenClaw's
        lambda p: p["request"].pop("sessionKey"),
        lambda p: p["request"].pop("command"),
    ],
)
async def test_unexpected_shape_is_dropped(mutate):
    approvals, channel, _ = make()
    payload = fixture("exec_requested")
    mutate(payload)
    approvals.on_event("exec.approval.requested", payload)
    assert channel.sent == [] and approvals.pending_for("conv-1") == []


async def test_other_sessions_and_expired_ones_are_ignored():
    approvals, channel, _ = make()
    other = fixture("exec_requested")
    other["request"]["sessionKey"] = "agent:main:main"
    approvals.on_event("exec.approval.requested", other)
    old = fixture("exec_requested")
    old["expiresAtMs"] = 1
    approvals.on_event("exec.approval.requested", old)
    assert channel.sent == []


async def test_repeated_request_is_shown_once():
    approvals, channel, _ = make()
    for _ in range(2):
        approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    assert len(channel.sent) == 1


async def test_resolve_answers_openclaw_and_closes_for_everyone():
    approvals, channel, oc = make()
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    approval = approvals.pending_for("conv-1")[0]
    assert await approvals.resolve(approval, "approve", "Sito") == "approved"
    assert oc.calls == [("exec.approval.resolve", {"id": "oc-exec-1", "decision": "allow-once"})]
    assert channel.sent[-1] == {
        "type": "approval_resolved", "id": approval.id, "conversation": "conv-1",
        "decision": "approved", "by": "Sito",
    }
    assert approvals.get(approval.id) is None and not approvals.waiting(CONV.session_key)
    assert approvals.recently_resolved(approval.id) == CONV
    with pytest.raises(ApprovalError, match="already_resolved"):
        await approvals.resolve(approval, "deny", "Ana")
    assert len(oc.calls) == 1


async def test_deny_sends_deny():
    approvals, _, oc = make()
    approvals.on_event("plugin.approval.requested", fixture("plugin_requested"))
    await approvals.resolve(approvals.pending_for("conv-1")[0], "deny", None)
    assert oc.calls == [("plugin.approval.resolve", {"id": "oc-plugin-1", "decision": "deny"})]


async def test_two_answers_at_once_only_one_reaches_openclaw():
    gate = asyncio.Event()

    class Slow(OpenClaw):
        async def request(self, method, params, timeout=10.0):
            self.calls.append((method, params))
            await gate.wait()
            return {}

    approvals, _, oc = make(Slow())
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    approval = approvals.pending_for("conv-1")[0]
    first = asyncio.create_task(approvals.resolve(approval, "approve", "Sito"))
    await asyncio.sleep(0)
    with pytest.raises(ApprovalError, match="already_resolved"):
        await approvals.resolve(approval, "deny", "Ana")
    gate.set()
    assert await first == "approved" and len(oc.calls) == 1


async def test_openclaw_down_keeps_it_pending():
    approvals, channel, _ = make(OpenClaw(fail=OrchestratorRequestError("orchestrator_unavailable")))
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    approval = approvals.pending_for("conv-1")[0]
    with pytest.raises(ApprovalError, match="orchestrator_unavailable"):
        await approvals.resolve(approval, "approve", "Sito")
    assert approvals.get(approval.id) is approval and len(channel.sent) == 1


async def test_openclaw_rejecting_one_it_still_has_keeps_it_pending():
    oc = OpenClaw(
        fail=OrchestratorRequestError(ORCHESTRATOR_ERROR, "INVALID"), only_resolve=True,
        lists={"exec.approval.list": [fixture("exec_requested")]},
    )
    approvals, channel, _ = make(oc)
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    approval = approvals.pending_for("conv-1")[0]
    with pytest.raises(ApprovalError, match="orchestrator_unavailable"):
        await approvals.resolve(approval, "approve", "Sito")
    assert approvals.get(approval.id) is approval and len(channel.sent) == 1


async def test_answer_reaching_openclaw_wins_over_expiry_meanwhile():
    gate = asyncio.Event()

    class Slow(OpenClaw):
        async def request(self, method, params, timeout=10.0):
            await gate.wait()
            return {}

    approvals, channel, _ = make(Slow(), now_ms=EXPIRES - 20)
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    answer = asyncio.create_task(approvals.resolve(approvals.pending_for("conv-1")[0], "approve", "Sito"))
    await asyncio.sleep(0.05)  # expires while being answered
    gate.set()
    assert await answer == "approved"
    assert [m["decision"] for m in channel.sent[1:]] == ["approved"]


async def test_resolved_in_openclaw_while_answering_wins_if_our_answer_fails():
    gate = asyncio.Event()

    class Failing(OpenClaw):
        async def request(self, method, params, timeout=10.0):
            await gate.wait()
            raise OrchestratorRequestError("orchestrator_unavailable")

    approvals, channel, _ = make(Failing())
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    answer = asyncio.create_task(approvals.resolve(approvals.pending_for("conv-1")[0], "approve", "Sito"))
    await asyncio.sleep(0)
    approvals.on_event("exec.approval.resolved", fixture("exec_resolved"))
    gate.set()
    with pytest.raises(ApprovalError, match="already_resolved"):
        await answer
    assert channel.sent[-1]["decision"] == "denied" and approvals.pending_for("conv-1") == []


async def test_openclaw_rejecting_means_it_was_already_gone():
    approvals, channel, _ = make(
        OpenClaw(
            fail=OrchestratorRequestError(ORCHESTRATOR_ERROR, "NOT_FOUND"), only_resolve=True,
            lists={"exec.approval.list": {"approvals": []}},  # OpenClaw no longer has it
        )
    )
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    approval = approvals.pending_for("conv-1")[0]
    with pytest.raises(ApprovalError, match="already_resolved"):
        await approvals.resolve(approval, "approve", "Sito")
    assert approvals.get(approval.id) is None
    assert channel.sent[-1]["decision"] == "resolved"


@pytest.mark.parametrize(("decision", "shown"), [("deny", "denied"), ("allow-once", "approved"), (None, "resolved")])
async def test_resolved_from_openclaw_disappears(decision, shown):
    approvals, channel, _ = make()
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    resolved = {"id": "oc-exec-1"} if decision is None else {"id": "oc-exec-1", "decision": decision}
    approvals.on_event("exec.approval.resolved", resolved)
    assert channel.sent[-1]["type"] == "approval_resolved" and channel.sent[-1]["decision"] == shown
    # Approved in OpenClaw shows who: «OpenClaw»; a denial or an unknown decision, nobody.
    assert channel.sent[-1]["by"] == (OPENCLAW_BY if shown == "approved" else None)
    assert approvals.pending_for("conv-1") == []


async def test_expires_when_openclaw_says():
    approvals, channel, _ = make(now_ms=EXPIRES - 20)  # 20 ms left
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    await asyncio.sleep(0.05)
    assert channel.sent[-1]["decision"] == "expired" and approvals.pending_for("conv-1") == []


def _ask_in(approvals: Approvals, conversation: str, n: int) -> None:
    payload = fixture("exec_requested")
    payload["id"] = f"oc-{conversation}-{n}"
    payload["request"]["sessionKey"] = f"agent:main:fogar:{conversation}"
    approvals.on_event("exec.approval.requested", payload)


async def test_pending_puts_the_one_that_expires_first_on_top_whatever_arrived_first():
    approvals, _, _ = make()
    for n, expires in enumerate((EXPIRES + 5000, EXPIRES, EXPIRES + 5000, EXPIRES + 1000)):
        payload = fixture("exec_requested")
        payload["id"], payload["expiresAtMs"] = f"oc-{n}", expires
        approvals.on_event("exec.approval.requested", payload)
    assert [a.source_id for a in approvals.pending()] == ["oc-1", "oc-3", "oc-0", "oc-2"]  # a tie: arrival


async def test_one_conversation_does_not_take_every_slot():
    approvals, _, _ = make()
    for n in range(MAX_PER_CONVERSATION + 3):
        _ask_in(approvals, "conv-1", n)
    _ask_in(approvals, "conv-2", 0)
    assert len(approvals.pending_for("conv-1")) == MAX_PER_CONVERSATION
    assert len(approvals.pending_for("conv-2")) == 1


async def test_pending_is_bounded():
    approvals, _, _ = make()
    for c in range(MAX_PENDING // MAX_PER_CONVERSATION + 1):
        for n in range(MAX_PER_CONVERSATION):
            _ask_in(approvals, f"u{c}~conv-{c + 10}", n)
    assert len(approvals._by_id) == MAX_PENDING


@pytest.mark.parametrize("who", ["u1", "tele"])
async def test_one_requester_does_not_take_every_slot_with_many_conversations(who):
    """Una persona (sus privadas) o un aparato del hogar (las suyas) tiene su cupo: el resto sigue
    teniendo sitio. Un aparato del hogar no gasta el de otro."""
    approvals, _, _ = make()
    for c in range(MAX_PENDING // MAX_PER_CONVERSATION + 1):
        for n in range(MAX_PER_CONVERSATION):
            _ask_in(approvals, f"{who}~{c}", n)
    assert len(approvals._by_id) == MAX_PER_REQUESTER < MAX_PENDING // 2
    for other in ("u2", "radio"):
        _ask_in(approvals, f"{other}~0", 0)
        assert len(approvals.pending_for(f"{other}~0")) == 1


async def test_backfill_reads_both_lists():
    oc = OpenClaw(lists={
        "exec.approval.list": {"approvals": [fixture("exec_requested")]},
        "plugin.approval.list": [fixture("plugin_requested")],
    })
    approvals, channel, _ = make(oc)
    await approvals.backfill()
    assert {m for m, _ in oc.calls} == {"exec.approval.list", "plugin.approval.list"}
    assert len(approvals.pending_for("conv-1")) == 2


async def test_backfill_closes_the_ones_openclaw_no_longer_has():
    oc = OpenClaw(lists={"exec.approval.list": {"approvals": [fixture("exec_requested")]}})
    approvals, channel, _ = make(oc)
    await approvals.backfill()
    assert len(approvals.pending_for("conv-1")) == 1
    oc.lists = {"exec.approval.list": {"approvals": []}}  # resolved during the outage
    await approvals.backfill()
    assert approvals.pending_for("conv-1") == [] and channel.sent[-1]["decision"] == "resolved"


async def test_cancelled_answer_leaves_it_pending_and_answerable():
    class Hangs(OpenClaw):
        async def request(self, method, params, timeout=10.0):
            await asyncio.Event().wait()
            return {}

    approvals, _, _ = make(Hangs())
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    approval = approvals.pending_for("conv-1")[0]
    task = asyncio.create_task(approvals.resolve(approval, "approve", "Sito"))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert approvals.get(approval.id) is approval and not approval.answering


async def test_backfill_without_openclaw_does_not_raise():
    approvals, _, _ = make(OpenClaw(fail=OrchestratorRequestError("orchestrator_unavailable")))
    await approvals.backfill()


async def test_dispatcher_routes_the_four_events():
    seen = []
    dispatcher = FrameDispatcher(TurnRegistry(), Channels())  # type: ignore[arg-type]
    dispatcher.on_approval = lambda event, payload: seen.append(event)
    for event in sorted(APPROVAL_EVENTS):
        await dispatcher.dispatch({"type": "event", "event": event, "payload": {}})
    assert seen == sorted(APPROVAL_EVENTS)


def test_the_agent_cannot_create_or_answer_approvals():
    """C5: the agent reaches the gateway only through the Fogar plugin (`PLUGIN_METHODS`); none of
    its methods touches approvals, and the ones the gateway answers are the `APPROVAL_METHODS`."""
    assert not PLUGIN_METHODS & APPROVAL_METHODS
    assert not any("approv" in m for m in PLUGIN_METHODS)


# --- grants for the Fogar plugin's sensitive tools --------------------------------------------

APPROVER = Actor("person", "admin", "home", "u-admin", "mac", frozenset({"home:admin"}), "http", "req-1")


def fogar_request(tool_call_id: str = "tc-9", plugin_id: str | None = "fogar") -> dict:
    payload = fixture("plugin_requested")
    payload["id"] = "oc-fogar-1"
    payload["request"].update(
        {"pluginId": plugin_id, "toolName": "tv_type", "toolCallId": tool_call_id, "severity": "critical"}
    )
    return payload


async def test_approved_in_fogar_grants_that_call_once_to_who_approved():
    approvals, _, _ = make()
    approvals.on_event("plugin.approval.requested", fogar_request())
    approval = approvals.pending_for("conv-1")[0]
    assert approval.level == "sensitive"
    await approvals.resolve(approval, "approve", "Sito", APPROVER)
    assert approvals.take_grant(CONV.session_key, "tc-other", "tv_type") is None
    assert approvals.take_grant(CONV.session_key, "tc-9", "tv_type") is APPROVER
    assert approvals.take_grant(CONV.session_key, "tc-9", "tv_type") is None  # one use


async def test_deleting_the_conversation_closes_what_waits_and_drops_its_grants():
    approvals, channel, oc = make()
    approvals.on_event("plugin.approval.requested", fogar_request())
    await approvals.resolve(approvals.pending_for("conv-1")[0], "approve", "Sito", APPROVER)
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    approval, answered = approvals.pending_for("conv-1")[0], len(oc.calls)
    approvals.close_conversation(CONV)
    assert (channel.sent[-1]["id"], channel.sent[-1]["decision"]) == (approval.id, "resolved")
    assert approvals.get(approval.id) is None and not approvals.waiting(CONV.session_key)
    with pytest.raises(ApprovalError):
        await approvals.resolve(approval, "approve", "Sito", APPROVER)
    assert len(oc.calls) == answered  # nothing reaches OpenClaw
    assert approvals.take_grant(CONV.session_key, "tc-9", "tv_type") is None


async def test_approved_in_openclaw_counts_as_the_machine():
    approvals, channel, _ = make()
    approvals.on_event("plugin.approval.requested", fogar_request())
    approvals.on_event("plugin.approval.resolved", {"id": "oc-fogar-1", "decision": "allow-once"})
    assert channel.sent[-1]["by"] == OPENCLAW_BY
    assert approvals.take_grant(CONV.session_key, "tc-9", "tv_type") is OPENCLAW_ACTOR


@pytest.mark.parametrize("how", ["deny", "deny-in-openclaw", "expired", "gone-after-reconnect"])
async def test_no_grant_without_an_approval(how):
    oc = OpenClaw(lists={"plugin.approval.list": {"approvals": []}, "exec.approval.list": {"approvals": []}})
    approvals, _, _ = make(oc, now_ms=EXPIRES - 20)
    approvals.on_event("plugin.approval.requested", fogar_request())
    approval = approvals.pending_for("conv-1")[0]
    if how == "deny":
        await approvals.resolve(approval, "deny", "Sito", APPROVER)
    elif how == "deny-in-openclaw":
        approvals.on_event("plugin.approval.resolved", {"id": "oc-fogar-1", "decision": "deny"})
    elif how == "expired":
        await asyncio.sleep(0.05)
    else:
        await approvals.backfill()
    assert approvals.pending_for("conv-1") == []
    assert approvals.take_grant(CONV.session_key, "tc-9", "tv_type") is None


@pytest.mark.parametrize("plugin_id", ["mail", None])
async def test_another_plugins_approval_grants_nothing(plugin_id):
    approvals, _, _ = make()
    approvals.on_event("plugin.approval.requested", fogar_request(plugin_id=plugin_id))
    await approvals.resolve(approvals.pending_for("conv-1")[0], "approve", "Sito", APPROVER)
    assert approvals.take_grant(CONV.session_key, "tc-9", "tv_type") is None


async def test_a_grant_expires():
    now = [1796650000000]
    approvals = Approvals(Index(), Channels(), OpenClaw().request, now_ms=lambda: now[0])
    approvals.on_event("plugin.approval.requested", fogar_request())
    await approvals.resolve(approvals.pending_for("conv-1")[0], "approve", "Sito", APPROVER)
    now[0] += GRANT_TTL_MS + 1
    assert approvals.take_grant(CONV.session_key, "tc-9", "tv_type") is None


async def test_a_grant_is_for_that_tool_only():
    approvals, _, _ = make()
    approvals.on_event("plugin.approval.requested", fogar_request())
    await approvals.resolve(approvals.pending_for("conv-1")[0], "approve", "Sito", APPROVER)
    assert approvals.take_grant(CONV.session_key, "tc-9", "tv_screenshot") is None
    assert approvals.take_grant(CONV.session_key, "tc-9", "tv_type") is None  # consumed by the try


async def test_a_call_waits_briefly_for_its_own_approval_to_close():
    # OpenClaw may hand over the call before the gateway hears the approval was resolved.
    approvals, _, _ = make()
    approvals.on_event("plugin.approval.requested", fogar_request())
    waiting = asyncio.create_task(approvals.wait_grant(CONV.session_key, "tc-9", "tv_type"))
    await asyncio.sleep(0.1)
    approvals.on_event("plugin.approval.resolved", {"id": "oc-fogar-1", "decision": "allow-once"})
    assert await waiting is OPENCLAW_ACTOR


async def test_without_an_open_approval_a_call_does_not_wait():
    approvals, _, _ = make()
    loop = asyncio.get_running_loop()
    start = loop.time()
    assert await approvals.wait_grant(CONV.session_key, "tc-9", "tv_type") is None
    assert loop.time() - start < 0.5


async def test_a_timed_out_answer_that_reached_openclaw_is_still_the_persons():
    approvals, channel, _ = make(OpenClaw(fail=OrchestratorRequestError("orchestrator_unavailable")))
    approvals.on_event("plugin.approval.requested", fogar_request())
    with pytest.raises(ApprovalError, match="orchestrator_unavailable"):
        await approvals.resolve(approvals.pending_for("conv-1")[0], "approve", "Sito", APPROVER)
    approvals.on_event("plugin.approval.resolved", {"id": "oc-fogar-1", "decision": "allow-once"})
    assert channel.sent[-1]["by"] == "Sito"
    assert approvals.take_grant(CONV.session_key, "tc-9", "tv_type") is APPROVER


async def test_an_approval_without_tool_name_grants_nothing():
    payload = fogar_request()
    payload["request"].pop("toolName")
    approvals, _, _ = make()
    approvals.on_event("plugin.approval.requested", payload)
    await approvals.resolve(approvals.pending_for("conv-1")[0], "approve", "Sito", APPROVER)
    assert approvals.take_grant(CONV.session_key, "tc-9", "tv_type") is None


async def test_approved_in_openclaw_while_our_answer_fails_still_grants_as_the_machine():
    gate = asyncio.Event()

    class Failing(OpenClaw):
        async def request(self, method, params, timeout=10.0):
            await gate.wait()
            raise OrchestratorRequestError("orchestrator_unavailable")

    approvals, _, _ = make(Failing())
    approvals.on_event("plugin.approval.requested", fogar_request())
    pending = approvals.pending_for("conv-1")[0]
    answer = asyncio.create_task(approvals.resolve(pending, "deny", "Ana", APPROVER))
    await asyncio.sleep(0)
    approvals.on_event("plugin.approval.resolved", {"id": "oc-fogar-1", "decision": "allow-once"})
    gate.set()
    with pytest.raises(ApprovalError):
        await answer
    assert approvals.take_grant(CONV.session_key, "tc-9", "tv_type") is OPENCLAW_ACTOR


async def test_one_requester_approving_many_does_not_drop_the_grants_of_others():
    """Las concesiones (30 s) tienen el mismo tope por quien pide: las de una persona no echan las de otra."""
    approvals, _, _ = make()

    async def approve(conversation: str, tool_call_id: str) -> None:
        payload = fogar_request(tool_call_id)
        payload["id"] = f"oc-{conversation}-{tool_call_id}"
        payload["request"]["sessionKey"] = f"agent:main:fogar:{conversation}"
        approvals.on_event("plugin.approval.requested", payload)
        [approval] = [a for a in approvals.pending_for(conversation) if a.tool_call_id == tool_call_id]
        await approvals.resolve(approval, "approve", "Sito", APPROVER)

    await approve("u2~0", "tc-ana")
    for n in range(MAX_GRANTS + 5):
        await approve(f"u1~{n}", f"tc-{n}")
    assert approvals.take_grant("agent:main:fogar:u2~0", "tc-ana", "tv_type") is APPROVER
    last = MAX_GRANTS + 4
    assert approvals.take_grant(f"agent:main:fogar:u1~{last}", f"tc-{last}", "tv_type") is APPROVER
