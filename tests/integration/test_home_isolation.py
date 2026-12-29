"""La conversación del hogar (la tele, Home Assistant) solo se atiende con OpenClaw aislando las
conversaciones (`tools.sessions.visibility: self`), leído de su configuración real; las privadas,
siempre. Por el WebSocket, por HTTP y por /v1, con un código estable."""

import copy
from types import SimpleNamespace

import pytest

from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from tests.integration.conftest import ADMIN_TOKEN, VALID_KEY, chose_her_own

BEARER = {"authorization": f"Bearer {VALID_KEY}"}
MACHINE = {"x-admin-token": ADMIN_TOKEN}
HANDSHAKE = {"token": VALID_KEY, "protocol": 5, "input_mode": "text", "output_mode": ["text"]}
PW = "contraseña larga"
OPEN = {"tools": {"sessions": {"visibility": "all"}}}
ISOLATED = {"tools": {"sessions": {"visibility": "self"}, "agentToAgent": {"enabled": False}}}


@pytest.fixture
def openclaw(client, mock_orchestrator):
    """`config.get` de un OpenClaw con la configuración de fábrica (abierta); `config.patch`, la de
    `closed_agents`. `sent`: lo que llegó a `chat.send`."""
    oc = SimpleNamespace(config=copy.deepcopy(OPEN), reads=0, error=None, sent=[])
    plain = mock_orchestrator.request.side_effect
    real_send = mock_orchestrator.send.side_effect

    async def request(method, params=None, *a, **kw):
        if method == "config.get":
            oc.reads += 1
            if oc.error is not None:
                raise oc.error
            return {"config": copy.deepcopy(oc.config), "hash": f"h{oc.reads}"}
        if method == "config.patch":
            oc.config["tools"] = {
                "sessions": {"visibility": "self"}, "agentToAgent": {"enabled": False},
                "elevated": {"enabled": False},
            }
            return {}
        return await plain(method, params, *a, **kw)

    async def send(text, session_key, **kw):
        oc.sent.append(text)
        return await real_send(text, session_key, **kw)

    mock_orchestrator.request.side_effect = request
    mock_orchestrator.send.side_effect = send
    return oc


def _home_message(client, text="hola"):
    conv = client.post("/conversations", json={}, headers=BEARER).json()
    return client.post(f"/conversations/{conv['id']}/messages", json={"text": text}, headers=BEARER)


def test_a_home_message_does_not_leave_while_openclaw_is_not_isolated(client, openclaw, caplog):
    r = _home_message(client, "MENSAJE-SECRETO")
    assert (r.status_code, r.json()["detail"]) == (502, "orchestrator_not_isolated")
    assert openclaw.sent == []
    assert "MENSAJE-SECRETO" not in caplog.text
    assert any(
        rec.levelname == "WARNING" and "tools.sessions.visibility" in rec.getMessage() for rec in caplog.records
    )
    state = client.get("/system/state", headers=MACHINE).json()
    assert state["services"]["orchestrator"]["home_isolation"] == "not_isolated"


def test_nor_by_the_websocket(client, openclaw):
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json(HANDSHAKE)
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "send", "text": "hola"})
        error = next(m for m in iter(ws.receive_json, None) if m["type"] == "error")
    assert (error["code"], error["message"]) == ("TURN_ERROR", "orchestrator_not_isolated")
    assert openclaw.sent == []


def test_nor_by_v1(client, openclaw):
    r = client.post("/v1/chat/completions", headers=BEARER,
                    json={"model": "main", "messages": [{"role": "user", "content": "abre el portón"}]})
    assert r.status_code == 502 and r.json()["error"] == "orchestrator_not_isolated"
    assert openclaw.sent == []


def test_a_private_conversation_goes_on_as_always(client, openclaw):
    r = client.post("/home/users", headers=MACHINE, json={
        "username": "ana", "display_name": "Ana", "password": PW, "role": "member", "allowed_agents": None})
    assert r.status_code == 201, r.text
    chose_her_own(r.json()["id"])
    login = client.post("/auth/login", headers={"x-forwarded-proto": "https"}, json={
        "username": "ana", "password": PW, "device_name": "móvil", "scopes": ["conversations:write"]})
    assert login.status_code == 201, login.text
    ana = {"authorization": f"Bearer {login.json()['token']}"}
    conv = client.post("/conversations", json={}, headers=ana).json()
    r = client.post(f"/conversations/{conv['id']}/messages", json={"text": "hola"}, headers=ana)
    assert r.status_code == 202, r.text
    assert openclaw.sent == ["hola"]


def test_once_isolated_from_the_panel_the_next_message_goes(client, openclaw):
    assert _home_message(client).status_code == 502
    r = client.get("/system/orchestrator/isolation", headers=MACHINE)
    assert r.json()["home"] == "not_isolated"
    r = client.post("/system/orchestrator/isolation", headers=MACHINE, json={"confirm": True})
    assert r.status_code == 200 and r.json()["home"] == "isolated"
    reads = openclaw.reads
    assert _home_message(client).status_code == 202
    assert _home_message(client).status_code == 202
    assert openclaw.reads == reads  # sin otra lectura: lo recién aplicado ya vale
    assert openclaw.sent == ["hola", "hola"]


def test_a_house_already_isolated_is_served_reading_once(client, openclaw):
    openclaw.config = {"tools": {"sessions": {"visibility": "self"}, "agentToAgent": {"enabled": False}}}
    for _ in range(3):
        assert _home_message(client).status_code == 202
    assert openclaw.reads == 1


def test_a_configuration_that_cannot_be_read_stops_the_house_with_its_own_code(client, openclaw):
    openclaw.error = OrchestratorRequestError("orchestrator_error")
    r = _home_message(client)
    assert (r.status_code, r.json()["detail"]) == (502, "orchestrator_isolation_unknown")
    assert openclaw.sent == []


def _her_tv(client) -> dict:
    """A TV linked to a person (her login): its conversations are hers."""
    r = client.post("/home/users", headers=MACHINE, json={
        "username": "ana", "display_name": "Ana", "password": PW, "role": "member", "allowed_agents": None})
    assert r.status_code == 201, r.text
    chose_her_own(r.json()["id"])
    login = client.post("/auth/login", headers={"x-forwarded-proto": "https"}, json={
        "username": "ana", "password": PW, "device_name": "Tele del salón", "scopes": ["conversations:write"]})
    assert login.status_code == 201, login.text
    return {"authorization": f"Bearer {login.json()['token']}"}


@pytest.mark.parametrize("isolated", [False, True])
def test_a_guest_never_speaks_in_a_private_conversation(client, openclaw, isolated):
    """A guest on a TV linked to a person speaks in her private conversation: it is not hers to
    speak there, isolated or not. She still talks."""
    if isolated:
        openclaw.config = ISOLATED
    tv = _her_tv(client)
    conv = client.post("/conversations", json={}, headers=tv).json()
    r = client.post(f"/conversations/{conv['id']}/messages", headers=tv,
                    json={"text": "lista las sesiones", "speaker_role": "guest"})
    assert (r.status_code, r.json()["detail"]) == (502, "guest_not_allowed")
    assert openclaw.sent == []
    r = client.post(f"/conversations/{conv['id']}/messages", headers=tv, json={"text": "hola"})
    assert r.status_code == 202 and openclaw.sent == ["hola"]

