"""`speaker_role` over HTTP (docs/client-protocol.md §4): the same optional field as the WebSocket
`send`, on `POST /conversations/{id}/messages` and on the first message of `POST /conversations`."""

import pytest

from fogar_gateway.services.channel import ConversationChannel
from tests.fakes.orchestrator import OrchestratorEvent
from tests.integration.conftest import VALID_KEY

BEARER = {"authorization": f"Bearer {VALID_KEY}"}


@pytest.fixture
def sent(monkeypatch, mock_orchestrator):
    async def stream(text, session_key=None):
        yield OrchestratorEvent(type="status", content="done")

    mock_orchestrator.stream_response = stream
    roles: list[str | None] = []
    real = ConversationChannel.send_user_message

    async def spy(self, sender, text, **kw):
        roles.append(kw.get("speaker_role"))
        return await real(self, sender, text, **kw)

    monkeypatch.setattr(ConversationChannel, "send_user_message", spy)
    return roles


@pytest.mark.parametrize(
    "body, role",
    [({}, None), ({"speaker_role": "guest"}, "guest"), ({"speaker_role": "admin"}, "member"),
     ({"speaker_role": "otro"}, "guest")],
)
def test_a_message_carries_who_speaks(client, sent, body, role):
    conv = client.post("/conversations", json={}, headers=BEARER).json()
    r = client.post(f"/conversations/{conv['id']}/messages", json={"text": "hola", **body}, headers=BEARER)
    assert r.status_code == 202, r.text
    assert sent == [role]


def test_the_first_message_of_a_new_conversation_too(client, sent):
    r = client.post("/conversations", json={"message": "hola", "speaker_role": "guest"}, headers=BEARER)
    assert r.status_code == 201, r.text
    assert sent == ["guest"]


@pytest.mark.parametrize("bad", [3, True, ["guest"]])
def test_a_speaker_role_that_is_not_text_is_a_422(client, sent, bad):
    conv = client.post("/conversations", json={}, headers=BEARER).json()
    r = client.post(f"/conversations/{conv['id']}/messages", json={"text": "hola", "speaker_role": bad}, headers=BEARER)
    assert r.status_code == 422
    assert sent == []
