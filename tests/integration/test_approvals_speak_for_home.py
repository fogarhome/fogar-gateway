# ruff: noqa: F401, F811 — fixtures de otros tests del repo
"""Decidir una aprobación del agente de una conversación del hogar es hablar por el hogar: quien no
puede escribir allí (un rol propio con «chat» y sin «Controlar la casa») tampoco aprueba. En su
conversación privada sigue aprobando. Datos falsos: el `w` de test_roles.py."""

from fogar_gateway.services.approvals import Approvals
from tests.integration.test_approval_routes import _ask
from tests.integration.test_person_agents import world
from tests.integration.test_roles import joan_with, w
from tests.unit.test_approvals import OpenClaw


def _approvals(client, w) -> OpenClaw:
    oc = OpenClaw()
    w["approvals"] = Approvals(client.app.state.conversations.index, client.app.state.channel_hub,
                               oc.request)
    client.app.state.approvals, w["portal"] = w["approvals"], client.portal
    return oc


def test_who_cannot_speak_for_the_home_does_not_approve_for_its_agent(client, w):
    joan_with(client, w, "chat")
    oc = _approvals(client, w)
    pending = _ask(w, w["comun"])
    write = client.post("/conversations/comun/messages", json={"text": "x"}, headers=w.joan)
    assert (write.status_code, write.json().get("detail")) == (403, "role_not_allowed")
    r = client.post(f"/approvals/{pending}", json={"decision": "approve"}, headers=w.joan)
    assert (r.status_code, r.json().get("detail")) == (403, "role_not_allowed"), r.text
    assert not [m for m, _ in oc.calls if m.endswith(".resolve")]


def test_who_controls_the_house_still_approves_there(client, w):
    joan_with(client, w, "chat", "house.view", "house.control")
    oc = _approvals(client, w)
    pending = _ask(w, w["comun"])
    r = client.post(f"/approvals/{pending}", json={"decision": "approve"}, headers=w.joan)
    assert r.status_code == 200, r.text
    assert [p.get("decision") for m, p in oc.calls if m.endswith(".resolve")] == ["allow-once"]
