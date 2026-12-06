"""Superficies de UI del chat (`fogar.ui`, fase C): `POST /conversations/{id}/ui-actions`, las
`surfaces` de `GET /conversations/{id}` y el evento `ui_surface` por `/events`. TestClient con la
app real y el orquestador falso."""

import pytest

from fogar_gateway.services import events as ev
from fogar_gateway.services import ui
from fogar_gateway.services.db_client import db_client
from fogar_gateway.services.ui_surfaces import publish
from tests.integration.conftest import ADMIN_TOKEN, CLIENT_ID
from tests.integration.test_events_route import BEARER, _conversation, _read, _reply

ADMIN = {"x-admin-token": ADMIN_TOKEN}
QUESTION = {
    "v": 1,
    "surfaceId": "srf-1",
    "blocks": [
        {
            "type": "options",
            "id": "blk-opt",
            "prompt": "¿A qué hora reservo?",
            "options": [
                {"value": "val-14", "label": "14:00"},
                {"value": "val-21", "label": "21:00"},
            ],
        },
        {"type": "approval", "id": "blk-apr", "title": "¿Pago la señal?"},
    ],
}


@pytest.fixture(autouse=True)
def short_streams(monkeypatch):
    monkeypatch.setattr(ev, "STREAM_MAX_S", 1.0)
    monkeypatch.setattr(ev, "KEEPALIVE_S", 0.2)


def _show(client, conv_id: str, raw: dict = QUESTION) -> dict:
    """Lo que hace `ui_show` del agente: guardar y publicar la superficie ya validada, en el
    hilo del event loop de la app (como una llamada de verdad)."""
    state = client.app.state
    conversation = state.conversations._get(conv_id)

    def show() -> dict:
        stored = state.ui_surfaces.put(conv_id, ui.parse_surface(raw))
        publish(state.channel_hub, conversation, stored)
        return stored

    return client.portal.call(show)


def _paints_ui(capabilities: list[str]) -> None:
    db_client._touch(CLIENT_ID, capabilities)  # como su handshake o su inicio de sesión


def test_an_answer_reaches_the_agent_as_a_message_with_labels(client, mock_orchestrator):  # C7'
    conv = _conversation(client)
    _show(client, conv["id"])
    sent: list[str] = []

    async def stream(text, session_key=None):
        sent.append(text)
        return
        yield

    mock_orchestrator.stream_response = stream
    r = client.post(
        f"/conversations/{conv['id']}/ui-actions",
        json={"surfaceId": "srf-1", "blockId": "blk-opt", "values": ["val-21"]},
        headers=BEARER,
    )
    assert r.status_code == 202, r.text
    assert r.json()["message_id"]
    assert sent == ["«¿A qué hora reservo?» → 21:00"]
    [surface] = client.get(f"/conversations/{conv['id']}", headers=ADMIN).json()["surfaces"]
    assert surface["answers"] == {"blk-opt": ["val-21"]}


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        (
            {"surfaceId": "srf-9", "blockId": "blk-opt", "values": ["val-14"]},
            404,
            "surface_not_found",
        ),
        ({"surfaceId": "srf-1", "blockId": "blk-9", "values": ["val-14"]}, 404, "block_not_found"),
        ({"surfaceId": "srf-1", "blockId": "blk-opt", "values": ["val-99"]}, 422, "invalid_answer"),
        (
            {"surfaceId": "srf-1", "blockId": "blk-apr", "decision": "approve", "values": ["x"]},
            422,
            "invalid_answer",
        ),
    ],
)
def test_invalid_answers_are_rejected(client, mock_orchestrator, body, status, code):  # C6'
    conv = _conversation(client)
    _show(client, conv["id"])
    r = client.post(f"/conversations/{conv['id']}/ui-actions", json=body, headers=BEARER)
    assert r.status_code == status and r.json()["detail"] == {"code": code}


def test_a_block_is_answered_once(client, mock_orchestrator):  # C6'
    conv = _conversation(client)
    _show(client, conv["id"])
    _reply(mock_orchestrator, "vale")
    body = {"surfaceId": "srf-1", "blockId": "blk-apr", "decision": "approve"}
    url = f"/conversations/{conv['id']}/ui-actions"
    assert client.post(url, json=body, headers=BEARER).status_code == 202
    r = client.post(url, json={**body, "decision": "reject"}, headers=BEARER)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "already_answered"}


def test_bad_bodies_and_who_may_answer(client, mock_orchestrator):
    conv = _conversation(client)
    _show(client, conv["id"])
    url = f"/conversations/{conv['id']}/ui-actions"
    ok = {"surfaceId": "srf-1", "blockId": "blk-opt", "values": ["val-14"]}
    assert client.post(url, json={**ok, "extra": 1}, headers=BEARER).status_code == 422
    assert client.post(url, json={**ok, "surfaceId": "srf-1\n"}, headers=BEARER).status_code == 422
    assert client.post(url, json=ok).status_code == 401
    r = client.post(url, json=ok, headers=ADMIN)  # la máquina no tiene aparato con el que hablar
    assert r.status_code == 403 and r.json()["detail"] == "user_required"
    assert client.post("/conversations/nope/ui-actions", json=ok, headers=BEARER).status_code == 404


def test_a_failed_send_undoes_the_answer(client, mock_orchestrator, monkeypatch):
    from fogar_gateway.api import conversation_routes

    conv = _conversation(client)
    _show(client, conv["id"])

    async def fails(*args, **kwargs):
        raise conversation_routes.HTTPException(status_code=503, detail="not_sent")

    monkeypatch.setattr(conversation_routes, "_send", fails)
    body = {"surfaceId": "srf-1", "blockId": "blk-opt", "values": ["val-14"]}
    r = client.post(f"/conversations/{conv['id']}/ui-actions", json=body, headers=BEARER)
    assert r.status_code == 503
    [surface] = client.get(f"/conversations/{conv['id']}", headers=ADMIN).json()["surfaces"]
    assert surface["answers"] == {}  # se puede volver a contestar


def test_surfaces_follow_what_the_device_paints(client):  # C4 en GET
    conv = _conversation(client)
    _show(client, conv["id"])
    url = f"/conversations/{conv['id']}"
    assert client.get(url, headers=BEARER).json()["surfaces"] == []  # sin `ui1-*`: nada
    _paints_ui(["ui1-options"])
    [degraded] = client.get(url, headers=BEARER).json()["surfaces"]
    assert degraded["blocks"] == [] and "14:00" in degraded["text"]  # le falta `approval`
    _paints_ui(["ui1-options", "ui1-approval"])
    [full] = client.get(url, headers=BEARER).json()["surfaces"]
    assert [b["id"] for b in full["blocks"]] == ["blk-opt", "blk-apr"]


def test_events_carry_the_surface_and_its_answer(client, mock_orchestrator):
    _paints_ui(["ui1-options", "ui1-approval"])
    conv = _conversation(client)
    _reply(mock_orchestrator, "vale")
    with client.stream("GET", "/events", headers=BEARER) as stream:
        lines = stream.iter_lines()
        _read(lines, until=lambda e: e["type"] == "ready")
        _show(client, conv["id"])
        shown = _read(lines, until=lambda e: e["type"] == "ui_surface")[-1]
        client.post(
            f"/conversations/{conv['id']}/ui-actions",
            json={"surfaceId": "srf-1", "blockId": "blk-opt", "values": ["val-14"]},
            headers=BEARER,
        )
        answered = _read(lines, until=lambda e: e["type"] == "ui_surface")[-1]
    assert shown[0] is not None  # con id: se reenvía al reanudar
    assert shown[1]["conversation"] == conv["id"] and shown[1]["surface"]["answers"] == {}
    assert answered[1]["surface"]["answers"] == {"blk-opt": ["val-14"]}
