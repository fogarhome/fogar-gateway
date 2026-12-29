# ruff: noqa: F811 — el fixture `user` se importa de test_admin_conversations
"""Archivar conversaciones: lo guarda Fogar (`archived_at`), no OpenClaw. Vuelven a la lista cuando
una persona escribe en ellas (WebSocket, POST o `/v1`), nunca con un aviso ni un encargo."""

import asyncio
import json
import time

import pytest
from sqlmodel import Session

from fogar_gateway.db.models import ClientRecord, ConversationRecord
from fogar_gateway.main import app
from fogar_gateway.services import events as ev
from tests.integration.conftest import ADMIN_TOKEN, CLIENT_ID, VALID_KEY
from tests.integration.test_admin_conversations import user  # noqa: F401
from tests.integration.test_events_route import _read

HOME = {"authorization": f"Bearer {VALID_KEY}"}


@pytest.fixture(autouse=True)
def short_streams(monkeypatch):
    monkeypatch.setattr(ev, "STREAM_MAX_S", 1.0)
    monkeypatch.setattr(ev, "KEEPALIVE_S", 0.2)


def _conversation(db_engine, conv_id, client_id=CLIENT_ID, owner=None, **fields) -> str:
    with Session(db_engine) as s:
        s.add(ConversationRecord(
            id=conv_id, client_id=client_id, owner_user_id=owner, agent="main",
            session_key=f"agent:main:fogar-{conv_id}", **{"kind": "created", "turn_count": 1, **fields},
        ))
        s.commit()
    return conv_id


def _ids(client, headers, query="") -> list[str]:
    r = client.get(f"/conversations{query}", headers=headers)
    assert r.status_code == 200, r.text
    return [c["id"] for c in r.json()]


def _archived(client, headers, conv_id) -> bool:
    return client.get(f"/conversations/{conv_id}", headers=headers).json()["archived"]


def _back(client, headers, conv_id) -> bool:
    """Vuelve a la lista (se apunta detrás del envío)."""
    until = time.monotonic() + 2
    while time.monotonic() < until:
        if not _archived(client, headers, conv_id):
            return True
        time.sleep(0.02)
    return False


def test_archive_and_back_are_idempotent_and_leave_it_readable(client, db_engine, mock_orchestrator):
    _conversation(db_engine, "c1")
    _conversation(db_engine, "c2")
    assert set(_ids(client, HOME)) == {"c1", "c2"} and _ids(client, HOME, "?archived=true") == []
    for _ in range(2):
        r = client.put("/conversations/c1/archive", headers=HOME)
        assert (r.status_code, r.content) == (204, b"")
        assert _ids(client, HOME) == ["c2"] and _ids(client, HOME, "?archived=true") == ["c1"]
    assert _archived(client, HOME, "c1") and not _archived(client, HOME, "c2")
    for _ in range(2):
        assert client.delete("/conversations/c1/archive", headers=HOME).status_code == 204
        assert set(_ids(client, HOME)) == {"c1", "c2"}
    # OpenClaw no se entera: archivada allí rechazaría los mensajes.
    assert not [c for c in mock_orchestrator.request.call_args_list if c.args[0] == "sessions.patch"]


def test_who_may_archive_is_who_may_write(client, user, db_engine):
    _conversation(db_engine, "casa")
    _conversation(db_engine, "mia", "mac", "sito")
    machine = {"x-admin-token": ADMIN_TOKEN}
    for method in ("put", "delete"):
        call = getattr(client, method)
        assert call("/conversations/mia/archive", headers=HOME).status_code == 404  # privada de otro
        assert call("/conversations/nada/archive", headers=HOME).status_code == 404
        r = call("/conversations/casa/archive", headers=machine)
        assert r.status_code == 403 and r.json()["detail"] == "user_required"
    # La de la casa, para todos: la archiva una persona y deja de salir en el aparato común.
    assert client.put("/conversations/casa/archive", headers=user).status_code == 204
    assert _ids(client, HOME) == []
    # Un aparato que solo lee no archiva.
    with Session(db_engine) as s:
        s.get(ClientRecord, CLIENT_ID).scopes = json.dumps(["conversations:read"])
        s.commit()
    r = client.delete("/conversations/casa/archive", headers=HOME)
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"
    assert _archived(client, HOME, "casa")


@pytest.mark.parametrize("way", ["post", "ws", "v1"])
def test_a_person_writing_brings_it_back(client, db_engine, way):
    _conversation(db_engine, "c1")
    client.put("/conversations/c1/archive", headers=HOME)
    if way == "post":
        r = client.post("/conversations/c1/messages", json={"text": "hola"}, headers=HOME)
        assert r.status_code == 202
    elif way == "v1":
        r = client.post("/v1/chat/completions", headers={**HOME, "x-fogar-conversation": "c1"},
                        json={"messages": [{"role": "user", "content": "hola"}]})
        assert r.status_code == 200, r.text
    else:
        with client.websocket_connect("/ws/stream") as ws:
            ws.send_json({"protocol": 5, "token": VALID_KEY, "conversation": "c1",
                          "input_mode": "text", "output_mode": ["text"]})
            while ws.receive_json()["type"] != "ready":
                pass
            assert _archived(client, HOME, "c1")  # abrirla no la saca
            ws.send_json({"type": "send", "text": "hola"})
            while ws.receive_json()["type"] != "turn_end":
                pass
    assert _back(client, HOME, "c1") and _ids(client, HOME) == ["c1"]


def test_an_order_or_a_push_leaves_it_archived(client, db_engine):
    """Los encargos van por el mismo `send_exclusive` que /v1, y todo turno pasa por `note_turn`."""
    _conversation(db_engine, "c1")
    client.put("/conversations/c1/archive", headers=HOME)

    async def order():
        conversation = await app.state.conversations.get("c1")
        done = await app.state.channel_hub.get_or_create(conversation).send_exclusive(
            "encargo", by_client_id=CLIENT_ID, by_name="x", sink=lambda e: None
        )
        await app.state.conversations.note_turn("c1")
        await asyncio.sleep(0.2)
        return done.error

    assert client.portal.call(order) is None
    assert _archived(client, HOME, "c1")


def test_events_go_once_and_only_to_who_sees_it(client, user, db_engine):
    _conversation(db_engine, "casa")
    _conversation(db_engine, "mia", "mac", "sito")
    with client.stream("GET", "/events", headers=HOME) as stream:
        lines = stream.iter_lines()
        _read(lines, until=lambda e: e["type"] == "ready")
        client.put("/conversations/mia/archive", headers=user)
        client.put("/conversations/casa/archive", headers=user)
        client.put("/conversations/casa/archive", headers=user)
        client.delete("/conversations/casa/archive", headers=user)
        got = [e for _, e in _read(lines)]
    assert [e for e in got if e["type"].startswith("conversation_")] == [
        {"type": "conversation_archived", "conversation": "casa"},
        {"type": "conversation_unarchived", "conversation": "casa"},
    ]


def test_the_feature_is_announced(client, user):
    assert "conversation_archive" in client.get("/auth/me", headers=user).json()["features"]

