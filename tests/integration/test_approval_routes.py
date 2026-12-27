"""`POST /approvals/{id}`, `GET /approvals` and `GET /conversations/{id}/approvals`: who may answer is decided by
`authorize` with the answering actor (chat UI piece 2), with a fake OpenClaw."""

import json
import time
from types import SimpleNamespace

import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import (
    DEFAULT_HOME_ID,
    AuditEventRecord,
    ClientRecord,
    ConversationRecord,
    HomeRecord,
)
from fogar_gateway.services.approvals import Approvals
from fogar_gateway.services.audit import AuditUnavailable
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.conversations import Conversation
from tests.integration.conftest import ADMIN_TOKEN
from tests.integration.test_auth import _add_user
from tests.unit.test_approvals import OpenClaw, fixture

CHAT = ["conversations:read", "conversations:write"]


def _device(db_engine, cid: str, scopes: list[str], user_id: str | None, home_id: str = DEFAULT_HOME_ID) -> dict:
    with Session(db_engine) as s:
        s.add(ClientRecord(id=cid, name=cid.title(), key_hash=hash_key(f"key-{cid}"), user_id=user_id,
                           home_id=home_id, scopes=json.dumps(scopes)))
        s.commit()
    return {"authorization": f"Bearer key-{cid}"}


def _conversation(
    db_engine, client, cid: str, device: str, owner: str | None, home_id: str = DEFAULT_HOME_ID
) -> Conversation:
    with Session(db_engine) as s:
        rec = ConversationRecord(id=cid, client_id=device, owner_user_id=owner, home_id=home_id, agent="main",
                                 session_key=f"agent:main:fogar:{cid}", kind="created")
        s.add(rec)
        s.commit()
        conv = Conversation.from_record(rec)
    client.app.state.conversations.index.add(conv)
    return conv


@pytest.fixture
def world(client, db_engine):
    sito, ana = _add_user(db_engine, "sito", "owner"), _add_user(db_engine, "ana")
    w = SimpleNamespace(
        sito_id=sito,
        owner=_device(db_engine, "sito-mac", [*CHAT, "home:read", "home:admin"], sito),
        ana=_device(db_engine, "ana-phone", CHAT, ana),
        salon=_device(db_engine, "salon", CHAT, None),
        reader=_device(db_engine, "lector", ["conversations:read"], ana),
        oc=OpenClaw(),
    )
    w.private_ana = _conversation(db_engine, client, "conv-ana", "ana-phone", ana)
    w.household = _conversation(db_engine, client, "conv-casa", "salon", None)
    w.approvals = Approvals(client.app.state.conversations.index, client.app.state.channel_hub, w.oc.request)
    client.app.state.approvals = w.approvals
    w.portal = client.portal  # on_event runs in the app's loop, as with the dispatcher
    return w


def _ask(world, conv: Conversation, *, high: bool = False, source: str = "oc-1") -> str:
    """One of normal risk (a plugin with `warning`, OpenClaw's default severity) or high risk
    (a command: always is)."""
    kind = "exec" if high else "plugin"
    payload = fixture(f"{kind}_requested")
    if not high:
        payload["request"]["severity"] = "warning"
    payload["id"] = source
    payload["request"]["sessionKey"] = conv.session_key
    payload["expiresAtMs"] = int(time.time() * 1000) + 120_000
    world.portal.call(world.approvals.on_event, f"{kind}.approval.requested", payload)
    return next(a.id for a in world.approvals.pending_for(conv.id) if a.source_id == source)


def _post(client, approval_id: str, headers: dict, decision: str = "approve"):
    return client.post(f"/approvals/{approval_id}", json={"decision": decision}, headers=headers)


def _rows(db_engine) -> list[AuditEventRecord]:
    with Session(db_engine) as s:
        return list(s.exec(select(AuditEventRecord).where(AuditEventRecord.action.like("approvals.%"))))


def test_without_credentials_is_401(client, world):
    approval = _ask(world, world.private_ana)
    assert client.post(f"/approvals/{approval}", json={"decision": "approve"}).status_code == 401
    assert world.oc.calls == []


def test_reader_without_write_is_403(client, world):
    approval = _ask(world, world.private_ana)
    assert _post(client, approval, world.reader).status_code == 403


@pytest.mark.parametrize(
    ("body", "field", "error"),
    [({}, "decision", "missing"), ({"decision": "yes"}, "decision", "choice"),
     # Fogar solo deja una vez o nada: «permitir siempre» no existe.
     ({"decision": "allow-always"}, "decision", "choice"), ({"decision": "always"}, "decision", "choice"),
     ({"decision": "approve", "x": 1}, "body", "unknown"), ([], "body", "type")],
)
def test_bad_body_is_422(client, world, body, field, error):
    approval = _ask(world, world.private_ana)
    r = client.post(f"/approvals/{approval}", json=body, headers=world.ana)
    assert r.status_code == 422 and r.json()["detail"] == {"code": "invalid_params", "field": field, "error": error}


def test_unknown_id_is_404(client, world):
    r = _post(client, "nope", world.ana)
    assert r.status_code == 404 and r.json()["detail"] == {"code": "approval_not_found"}


def test_the_person_of_the_conversation_approves(client, world, db_engine):
    approval = _ask(world, world.private_ana)
    r = _post(client, approval, world.ana)
    assert r.status_code == 200 and r.json() == {"id": approval, "decision": "approved"}
    assert world.oc.calls == [("plugin.approval.resolve", {"id": "oc-1", "decision": "allow-once"})]
    [row] = _rows(db_engine)
    assert row.action == "approvals.resolve" and row.outcome == "approved" and row.resource_id == approval
    assert _post(client, approval, world.ana).json()["detail"] == {"code": "already_resolved"}


def test_someone_who_does_not_see_the_conversation_gets_404(client, world):
    approval = _ask(world, world.private_ana)
    assert _post(client, approval, world.owner).status_code == 404  # not even as owner: it is private
    assert _post(client, approval, world.salon).status_code == 404
    assert world.oc.calls == [] and world.approvals.get(approval) is not None


def test_high_risk_in_a_members_private_conversation_is_blocked(client, world, db_engine):
    approval = _ask(world, world.private_ana, high=True)
    r = _post(client, approval, world.ana)
    assert r.status_code == 403 and world.oc.calls == []
    assert world.approvals.get(approval) is not None  # still pending (C3)
    assert any(row.action == "approvals.resolve.sensitive" and row.effect == "deny" for row in _rows(db_engine))


def test_high_risk_in_the_household_goes_to_an_admin(client, world):
    approval = _ask(world, world.household, high=True)
    assert _post(client, approval, world.salon).status_code == 403  # a household device cannot
    assert _post(client, approval, world.ana).status_code == 403  # nor can a member
    r = _post(client, approval, world.owner, "deny")
    assert r.status_code == 200 and r.json()["decision"] == "denied"
    assert world.oc.calls == [("exec.approval.resolve", {"id": "oc-1", "decision": "deny"})]


def test_high_risk_without_audit_is_not_answered(client, world, monkeypatch):
    from fogar_gateway.api import approval_routes

    async def broken(*args, **kwargs):
        raise AuditUnavailable

    monkeypatch.setattr(approval_routes, "audit_required", broken)
    approval = _ask(world, world.household, high=True)
    r = _post(client, approval, world.owner)
    assert r.status_code == 503 and r.json()["detail"] == {"code": "audit_unavailable"}
    assert world.oc.calls == [] and world.approvals.get(approval) is not None


def test_high_risk_is_audited_before_answering(client, world, db_engine):
    approval = _ask(world, world.household, high=True)
    assert _post(client, approval, world.owner).status_code == 200
    outcomes = [r.outcome for r in _rows(db_engine) if r.action == "approvals.resolve.sensitive"]
    assert outcomes[-2:] == ["executing", "approved"]


def test_closed_one_is_409_only_for_who_sees_the_conversation(client, world):
    approval = _ask(world, world.private_ana)
    assert _post(client, approval, world.ana).status_code == 200
    assert _post(client, approval, world.ana).status_code == 409
    assert _post(client, approval, world.salon).status_code == 404  # does not reveal it existed


def test_normal_household_approval_any_device_of_the_home(client, world):
    approval = _ask(world, world.household)
    assert _post(client, approval, world.salon).status_code == 200


def test_machine_can_answer(client, world):
    approval = _ask(world, world.private_ana)
    assert _post(client, approval, {"x-admin-token": ADMIN_TOKEN}).status_code == 200


def test_openclaw_down_is_503_and_stays_pending(client, world):
    from fogar_gateway.services.openclaw.client import OrchestratorRequestError

    approval = _ask(world, world.private_ana)
    world.oc.fail = OrchestratorRequestError("orchestrator_unavailable")
    r = _post(client, approval, world.ana)
    assert r.status_code == 503 and r.json()["detail"] == {"code": "orchestrator_unavailable"}
    assert world.approvals.get(approval) is not None


def _open(client, key: str, conversation: str):
    ws = client.websocket_connect("/ws/stream")
    ws.__enter__()
    ws.send_json({"token": key, "protocol": 5, "input_mode": "text", "output_mode": ["text"],
                  "conversation": conversation})
    ready = next(m for m in iter(ws.receive_json, None) if m["type"] in ("ready", "error"))
    assert ready["type"] == "ready", ready
    return ws


def test_requested_and_resolved_reach_the_open_chat(client, world):
    ws = _open(client, "key-ana-phone", "conv-ana")
    try:
        approval = _ask(world, world.private_ana)
        requested = next(m for m in iter(ws.receive_json, None) if m["type"].startswith("approval"))
        assert requested["type"] == "approval_requested" and requested["id"] == approval
        assert _post(client, approval, world.ana).status_code == 200
        resolved = next(m for m in iter(ws.receive_json, None) if m["type"].startswith("approval"))
        assert resolved == {"type": "approval_resolved", "id": approval, "conversation": "conv-ana",
                            "decision": "approved", "by": resolved["by"]}
    finally:
        ws.__exit__(None, None, None)


def test_the_household_chat_does_not_get_someone_elses_approval(client, world):
    ws = _open(client, "key-salon", "conv-casa")
    try:
        _ask(world, world.private_ana)  # Ana's private one: the living-room device cannot see it
        mine = _ask(world, world.household, source="oc-2")
        first = next(m for m in iter(ws.receive_json, None) if m["type"].startswith("approval"))
        assert first["id"] == mine and first["conversation"] == "conv-casa"
    finally:
        ws.__exit__(None, None, None)


def test_approving_a_fogar_tool_call_grants_it_to_the_person_who_approved(client, world):
    payload = fixture("plugin_requested")
    payload["id"] = "oc-tool"
    payload["expiresAtMs"] = int(time.time() * 1000) + 120_000
    payload["request"].update({
        "sessionKey": world.household.session_key, "pluginId": "fogar", "toolName": "tv_type",
        "toolCallId": "tc-9", "severity": "critical",
    })
    world.portal.call(world.approvals.on_event, "plugin.approval.requested", payload)
    [approval] = world.approvals.pending_for(world.household.id)
    assert _post(client, approval.id, world.ana).status_code == 403  # a member cannot
    assert _post(client, approval.id, world.owner).status_code == 200
    granted = world.approvals.take_grant(world.household.session_key, "tc-9", "tv_type")
    assert granted is not None and granted.user_id == world.sito_id and granted.kind == "person"


def test_list_pending_of_a_visible_conversation(client, world):
    approval = _ask(world, world.private_ana)
    r = client.get("/conversations/conv-ana/approvals", headers=world.ana)
    assert r.status_code == 200 and [a["id"] for a in r.json()] == [approval]
    assert r.json()[0]["type"] == "approval_requested"
    assert client.get("/conversations/conv-ana/approvals", headers=world.owner).status_code == 404


def test_inbox_lists_every_pending_one_the_caller_sees(client, world, db_engine):
    mine = _ask(world, world.private_ana, source="oc-1")
    house = _ask(world, world.household, source="oc-2")
    ids = lambda h: [a["id"] for a in client.get("/approvals", headers=h).json()]  # noqa: E731
    assert ids(world.ana) == [mine, house]  # same expiry window: arrival order
    assert ids(world.reader) == [mine, house]  # conversations:read is enough
    assert ids(world.owner) == [house]  # never someone else's private conversation
    assert ids(world.salon) == [house]
    machine = client.get("/approvals", headers={"x-admin-token": ADMIN_TOKEN}).json()
    assert [a["id"] for a in machine] == [mine, house]
    assert machine[0] == world.approvals.get(mine).requested()  # shaped like approval_requested


def _allow_agents(db_engine, device: str, agents: list[str]) -> None:
    with Session(db_engine) as s:
        row = s.get(ClientRecord, device)
        row.allowed_agents = json.dumps(agents)
        s.add(row)
        s.commit()


def test_inbox_respects_the_devices_allowed_agents(client, world, db_engine):
    _ask(world, world.household)
    assert len(client.get("/approvals", headers=world.salon).json()) == 1
    _allow_agents(db_engine, "salon", ["other"])
    assert client.get("/approvals", headers=world.salon).json() == []  # like /events' attach


def test_a_device_cannot_answer_an_approval_of_an_agent_it_may_not_use(client, world, db_engine):
    approval = _ask(world, world.household)  # agent "main"
    _allow_agents(db_engine, "salon", ["other"])
    r = _post(client, approval, world.salon)
    assert r.status_code == 404 and r.json()["detail"] == {"code": "approval_not_found"}
    assert world.oc.calls == [] and world.approvals.get(approval) is not None
    _allow_agents(db_engine, "salon", ["main"])  # with the agent allowed, the same answer works
    assert _post(client, approval, world.salon).status_code == 200


def test_a_closed_approval_of_a_forbidden_agent_is_404_not_409(client, world, db_engine):
    approval = _ask(world, world.household)
    assert _post(client, approval, world.salon).status_code == 200
    _allow_agents(db_engine, "salon", ["other"])
    assert _post(client, approval, world.salon).status_code == 404  # does not reveal it existed


def test_inbox_needs_read_scope(client, world, db_engine):
    writer = _device(db_engine, "solo-voz", ["home:read"], None)
    assert client.get("/approvals", headers=writer).status_code == 403
    assert client.get("/approvals").status_code == 401


def test_another_homes_conversation_never_reaches_the_inbox_nor_can_be_answered(client, world, db_engine):
    with Session(db_engine) as s:
        s.add(HomeRecord(id="otra", name="Otra casa"))
        s.commit()
    other = _device(db_engine, "otra-sala", CHAT, None, home_id="otra")
    foreign = _conversation(db_engine, client, "conv-otra", "otra-sala", None, home_id="otra")
    mine = _ask(world, world.household, source="oc-1")
    theirs = _ask(world, foreign, source="oc-2")
    ids = lambda h: [a["id"] for a in client.get("/approvals", headers=h).json()]  # noqa: E731
    assert ids(world.salon) == [mine] and ids(other) == [theirs]  # each home sees only its own
    assert ids(world.owner) == [mine]  # this home's owner: sees this home's household one, never the other home's
    assert _post(client, theirs, world.salon).status_code == 404
    assert _post(client, mine, other).status_code == 404
    assert world.oc.calls == [] and world.approvals.get(theirs) is not None
    assert [a["id"] for a in client.get("/approvals", headers={"x-admin-token": ADMIN_TOKEN}).json()] == [mine, theirs]


def test_a_resolved_approval_leaves_the_inbox(client, world):
    first = _ask(world, world.household, source="oc-1")
    second = _ask(world, world.household, source="oc-2")
    ids = lambda: [a["id"] for a in client.get("/approvals", headers=world.salon).json()]  # noqa: E731
    assert ids() == [first, second]
    assert _post(client, first, world.salon, "deny").status_code == 200
    assert ids() == [second]
    assert _post(client, second, world.salon).status_code == 200
    assert ids() == []
