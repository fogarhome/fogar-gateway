"""`POST /approvals/{id}` y `GET /conversations/{id}/approvals`: quién contesta lo decide `authorize`
con el actor que contesta (pieza 2 de la UI del chat), con un OpenClaw falso."""

import json
from types import SimpleNamespace

import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import AuditEventRecord, ClientRecord, ConversationRecord
from fogar_gateway.services.approvals import Approvals
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.conversations import Conversation
from tests.integration.conftest import ADMIN_TOKEN
from tests.integration.test_auth import _add_user
from tests.unit.test_approvals import OpenClaw, fixture

CHAT = ["conversations:read", "conversations:write"]


def _device(db_engine, cid: str, scopes: list[str], user_id: str | None) -> dict:
    with Session(db_engine) as s:
        s.add(ClientRecord(id=cid, name=cid.title(), key_hash=hash_key(f"key-{cid}"), user_id=user_id,
                           scopes=json.dumps(scopes)))
        s.commit()
    return {"authorization": f"Bearer key-{cid}"}


def _conversation(db_engine, client, cid: str, device: str, owner: str | None) -> Conversation:
    with Session(db_engine) as s:
        rec = ConversationRecord(id=cid, client_id=device, owner_user_id=owner, agent="main",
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
    w.portal = client.portal  # on_event corre en el loop de la app, como con el dispatcher
    return w


def _ask(world, conv: Conversation, kind: str = "exec", source: str = "oc-1") -> str:
    payload = fixture(f"{kind}_requested")
    payload["id"] = source
    payload["request"]["sessionKey"] = conv.session_key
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
    assert world.oc.calls == [("exec.approval.resolve", {"id": "oc-1", "decision": "allow-once"})]
    [row] = _rows(db_engine)
    assert row.action == "approvals.resolve" and row.outcome == "approved" and row.resource_id == approval
    assert _post(client, approval, world.ana).json()["detail"] == {"code": "already_resolved"}


def test_someone_who_does_not_see_the_conversation_gets_404(client, world):
    approval = _ask(world, world.private_ana)
    assert _post(client, approval, world.owner).status_code == 404  # ni siendo owner: es privada
    assert _post(client, approval, world.salon).status_code == 404
    assert world.oc.calls == [] and world.approvals.get(approval) is not None


def test_high_risk_in_a_members_private_conversation_is_blocked(client, world, db_engine):
    approval = _ask(world, world.private_ana, kind="plugin")
    r = _post(client, approval, world.ana)
    assert r.status_code == 403 and world.oc.calls == []
    assert world.approvals.get(approval) is not None  # sigue pendiente (C3)
    assert any(row.action == "approvals.resolve.sensitive" and row.effect == "deny" for row in _rows(db_engine))


def test_high_risk_in_the_household_goes_to_an_admin(client, world):
    approval = _ask(world, world.household, kind="plugin")
    assert _post(client, approval, world.salon).status_code == 403  # un aparato del hogar, no
    assert _post(client, approval, world.ana).status_code == 403  # un miembro, tampoco
    r = _post(client, approval, world.owner, "deny")
    assert r.status_code == 200 and r.json()["decision"] == "denied"
    assert world.oc.calls == [("plugin.approval.resolve", {"id": "oc-1", "decision": "deny"})]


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


def test_list_pending_of_a_visible_conversation(client, world):
    approval = _ask(world, world.private_ana)
    r = client.get("/conversations/conv-ana/approvals", headers=world.ana)
    assert r.status_code == 200 and [a["id"] for a in r.json()] == [approval]
    assert r.json()[0]["type"] == "approval_requested"
    assert client.get("/conversations/conv-ana/approvals", headers=world.owner).status_code == 404
