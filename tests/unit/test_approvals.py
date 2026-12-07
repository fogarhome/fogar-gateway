"""Puente de aprobaciones de OpenClaw (`services/approvals.py`), con un OpenClaw y un canal falsos."""

import asyncio
import copy
import json
from pathlib import Path

import pytest

from fogar_gateway.services.approvals import (
    MAX_PENDING,
    SUMMARY_MAX,
    ApprovalError,
    Approvals,
    parse,
)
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


def fixture(name: str) -> dict:
    return copy.deepcopy(FIX[name])


class Index:
    def get(self, session_key: str) -> Conversation | None:
        return CONV if session_key == CONV.session_key else None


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
    def __init__(self, fail: Exception | None = None, lists: dict | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.fail = fail
        self.lists = lists or {}

    async def request(self, method: str, params: dict, timeout: float = 10.0) -> dict:
        self.calls.append((method, params))
        if self.fail is not None:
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
    assert sent["kind"] == "exec" and sent["risk"] == "normal"
    assert sent["summary"] == "gh pr merge 517 --squash"
    assert sent["id"] != "oc-exec-1" and "oc-exec-1" not in json.dumps(sent)  # el id de OpenClaw no sale
    assert approvals.pending_for("conv-1")[0].level == "operate"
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


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.pop("id"),
        lambda p: p.pop("request"),
        lambda p: p.__setitem__("expiresAtMs", "mañana"),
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


async def test_openclaw_rejecting_means_it_was_already_gone():
    approvals, channel, _ = make(OpenClaw(fail=OrchestratorRequestError(ORCHESTRATOR_ERROR, "NOT_FOUND")))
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
    assert channel.sent[-1]["by"] is None and approvals.pending_for("conv-1") == []


async def test_expires_when_openclaw_says():
    approvals, channel, _ = make(now_ms=4102444800000 - 20)  # le quedan 20 ms
    approvals.on_event("exec.approval.requested", fixture("exec_requested"))
    await asyncio.sleep(0.05)
    assert channel.sent[-1]["decision"] == "expired" and approvals.pending_for("conv-1") == []


async def test_pending_is_bounded():
    approvals, channel, _ = make()
    for n in range(MAX_PENDING + 3):
        payload = fixture("exec_requested")
        payload["id"] = f"oc-{n}"
        approvals.on_event("exec.approval.requested", payload)
    assert len(approvals.pending_for("conv-1")) == MAX_PENDING


async def test_backfill_reads_both_lists():
    oc = OpenClaw(lists={
        "exec.approval.list": {"approvals": [fixture("exec_requested")]},
        "plugin.approval.list": [fixture("plugin_requested")],
    })
    approvals, channel, _ = make(oc)
    await approvals.backfill()
    assert {m for m, _ in oc.calls} == {"exec.approval.list", "plugin.approval.list"}
    assert len(approvals.pending_for("conv-1")) == 2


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
    """C5: el agente llega al gateway solo por el plugin Fogar (`PLUGIN_METHODS`); ninguno de sus
    métodos toca aprobaciones, y las que contesta el gateway son las de `APPROVAL_METHODS`."""
    assert not PLUGIN_METHODS & APPROVAL_METHODS
    assert not any("approv" in m for m in PLUGIN_METHODS)
