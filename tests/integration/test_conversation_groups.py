# ruff: noqa: F811 — el fixture `user` se importa de test_admin_conversations
"""Grupos de conversaciones: los de OpenClaw (`category` y `sessions.groups.*`), sin copia propia."""

from unittest.mock import AsyncMock

import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import AuditEventRecord, ConversationRecord
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from tests.integration.conftest import CLIENT_ID
from tests.integration.test_admin_conversations import user  # noqa: F401
from tests.integration.test_auth import _add_user


class FakeOpenClaw:
    """El catálogo y la `category` de cada sesión, como los guarda OpenClaw."""

    def __init__(self) -> None:
        self.groups = ["Transcriptor"]
        self.category: dict[str, str] = {}
        self.calls: list[tuple[str, dict]] = []

    def _catalog(self) -> dict:
        return {"groups": [{"name": n, "position": i} for i, n in enumerate(self.groups)]}

    async def request(self, method, params, timeout=10.0):
        self.calls.append((method, params))
        if method == "sessions.list":
            rows = [{"key": k, "category": c} for k, c in self.category.items()]
            return {"sessions": rows, "hasMore": False}
        if method == "sessions.groups.list":
            return self._catalog()
        if method == "sessions.groups.create":
            if params["name"] not in self.groups:
                self.groups.append(params["name"])
            return {"ok": True, **self._catalog()}
        if method == "sessions.groups.rename":
            self.groups = [params["to"] if n == params["name"] else n for n in self.groups]
            self.category = {k: params["to"] if c == params["name"] else c for k, c in self.category.items()}
            return {"ok": True, **self._catalog(), "updatedSessions": 1}
        if method == "sessions.groups.delete":
            self.groups.remove(params["name"])
            self.category = {k: c for k, c in self.category.items() if c != params["name"]}
            return {"ok": True, **self._catalog()}
        if method == "sessions.patch":
            assert set(params) == {"key", "category"}  # nunca otro campo
            if params["category"] is None:
                self.category.pop(params["key"], None)
            else:
                self.category[params["key"]] = params["category"]
                if params["category"] not in self.groups:
                    self.groups.append(params["category"])  # OpenClaw lo registra
            return {"ok": True, "key": params["key"]}
        raise AssertionError(method)


@pytest.fixture
def openclaw(mock_orchestrator):
    fake = FakeOpenClaw()
    mock_orchestrator.request = AsyncMock(wraps=fake.request)
    return fake


def _conversation(db_engine, conv_id: str, client_id: str, owner_user_id: str | None) -> str:
    with Session(db_engine) as s:
        s.add(ConversationRecord(
            id=conv_id, client_id=client_id, owner_user_id=owner_user_id, agent="main",
            session_key=f"agent:main:{conv_id}", kind="created", turn_count=1,
        ))
        s.commit()
    return conv_id


def test_list_create_and_move(client, user, openclaw, db_engine):
    mine = _conversation(db_engine, "c-sito", "mac", "sito")
    assert client.get("/conversations/groups", headers=user).json() == {"groups": ["Transcriptor"]}

    r = client.post("/conversations/groups", json={"name": " Otro trabajo "}, headers=user)
    assert r.status_code == 201 and r.json() == {"groups": ["Transcriptor", "Otro trabajo"]}
    assert ("sessions.groups.create", {"name": "Otro trabajo"}) in openclaw.calls

    [row] = client.get("/conversations", headers=user).json()
    assert row["group"] is None
    r = client.put(f"/conversations/{mine}/group", json={"group": "Transcriptor"}, headers=user)
    assert r.status_code == 200 and r.json() == {"group": "Transcriptor"}
    assert ("sessions.patch", {"key": "agent:main:c-sito", "category": "Transcriptor"}) in openclaw.calls
    # La lista no espera a que caduque la caché: el cambio se ve ya.
    assert client.get("/conversations", headers=user).json()[0]["group"] == "Transcriptor"
    assert client.get(f"/conversations/{mine}", headers=user).json()["group"] == "Transcriptor"

    r = client.put(f"/conversations/{mine}/group", json={"group": None}, headers=user)
    assert r.status_code == 200
    assert ("sessions.patch", {"key": "agent:main:c-sito", "category": None}) in openclaw.calls
    assert client.get("/conversations", headers=user).json()[0]["group"] is None


def test_the_body_is_strict_and_the_name_is_checked(client, user, openclaw, db_engine):
    mine = _conversation(db_engine, "c-sito", "mac", "sito")
    url = f"/conversations/{mine}/group"
    assert client.put(url, json={}, headers=user).status_code == 422  # `group` es obligatorio
    # Ningún campo del cliente llega a sessions.patch.
    assert client.put(url, json={"group": "x", "model": "otro"}, headers=user).status_code == 422
    for bad in ("", "   ", "a\u202eb", "a\x00b", "a\nb", "x" * 513, "\U0001f600" * 257):
        r = client.put(url, json={"group": bad}, headers=user)
        assert r.status_code == 422, repr(bad)
        assert bad.strip() == "" or bad not in r.text  # el error no repite el nombre
    assert client.put(url, json={"group": "\U0001f600" * 256}, headers=user).status_code == 200
    assert client.post("/conversations/groups", json={"name": "a\u200bb"}, headers=user).status_code == 422
    assert not [c for c in openclaw.calls if c[0] in ("sessions.patch", "sessions.groups.create")][1:]


def test_rename_and_delete_are_for_admins(client, user, admin_headers, openclaw, db_engine):
    mine = _conversation(db_engine, "c-sito", "mac", "sito")
    openclaw.category["agent:main:c-sito"] = "Transcriptor"
    # Un miembro no reescribe las sesiones de otros: 403 sin tocar OpenClaw.
    assert client.patch("/conversations/groups/Transcriptor", json={"name": "T"}, headers=user).status_code == 403
    assert client.delete("/conversations/groups/Transcriptor", headers=user).status_code == 403
    assert not [c for c in openclaw.calls if c[0] in ("sessions.groups.rename", "sessions.groups.delete")]

    client.post("/conversations/groups", json={"name": "Otro/trabajo"}, headers=user)
    r = client.patch("/conversations/groups/Transcriptor", json={"name": "Otro/trabajo"}, headers=admin_headers)
    assert r.status_code == 409 and r.json()["detail"] == "group_exists"
    r = client.patch("/conversations/groups/Nada", json={"name": "X"}, headers=admin_headers)
    assert r.status_code == 404 and r.json()["detail"] == "group_not_found"

    client.get("/conversations", headers=user)  # la lectura de la que salen los grupos
    r = client.patch("/conversations/groups/Transcriptor", json={"name": "Voz"}, headers=admin_headers)
    assert r.status_code == 200 and r.json() == {"groups": ["Voz", "Otro/trabajo"]}
    assert client.get(f"/conversations/{mine}", headers=user).json()["group"] == "Voz"

    r = client.delete("/conversations/groups/Otro/trabajo", headers=admin_headers)  # con «/»
    assert r.status_code == 200 and r.json() == {"groups": ["Voz"]}
    r = client.delete("/conversations/groups/Voz", headers=admin_headers)
    assert r.status_code == 200 and r.json() == {"groups": []}
    assert client.get(f"/conversations/{mine}", headers=user).json()["group"] is None
    with Session(db_engine) as s:
        rows = s.exec(select(AuditEventRecord).where(AuditEventRecord.effect == "allow")).all()
    assert sorted(r.action for r in rows if r.action.startswith("conversations.groups")) == [
        "conversations.groups.delete", "conversations.groups.delete", "conversations.groups.rename",
    ]
    assert not any("Voz" in str(r.model_dump()) for r in rows)  # el nombre nunca va a la auditoría


def test_someone_elses_private_conversation_cannot_be_moved(client, user, openclaw, db_engine):
    ana = _add_user(db_engine, "ana")
    hers = _conversation(db_engine, "c-ana", CLIENT_ID, ana)
    r = client.put(f"/conversations/{hers}/group", json={"group": "Transcriptor"}, headers=user)
    assert r.status_code == 404  # como cualquier otra ruta: ni se dice que existe
    assert not [c for c in openclaw.calls if c[0] == "sessions.patch"]
    with Session(db_engine) as s:
        [deny] = s.exec(select(AuditEventRecord).where(AuditEventRecord.reason == "not_visible")).all()
    assert (deny.action, deny.resource_id) == ("conversations.group.set", hers)


@pytest.mark.parametrize(("code", "status"), [
    ("orchestrator_unavailable", 503), ("orchestrator_disconnected", 503), ("orchestrator_error", 502),
])
def test_openclaw_down_is_a_stable_error(client, user, mock_orchestrator, db_engine, code, status):
    mine = _conversation(db_engine, "c-sito", "mac", "sito")
    mock_orchestrator.request = AsyncMock(side_effect=OrchestratorRequestError(code))
    for r in (
        client.get("/conversations/groups", headers=user),
        client.post("/conversations/groups", json={"name": "X"}, headers=user),
        client.put(f"/conversations/{mine}/group", json={"group": "X"}, headers=user),
    ):
        assert (r.status_code, r.json()["detail"]) == (status, code)
    # La lista sale igual, sin títulos ni grupos.
    [row] = client.get("/conversations", headers=user).json()
    assert (row["title"], row["group"]) == (None, None)


def test_the_catalog_has_a_cap(client, user, openclaw, db_engine, monkeypatch):
    from fogar_gateway.api import conversation_routes

    monkeypatch.setattr(conversation_routes, "MAX_GROUPS", 2)
    mine = _conversation(db_engine, "c-sito", "mac", "sito")
    assert client.post("/conversations/groups", json={"name": "B"}, headers=user).status_code == 201
    for r in (
        client.post("/conversations/groups", json={"name": "C"}, headers=user),
        client.put(f"/conversations/{mine}/group", json={"group": "C"}, headers=user),
    ):
        assert (r.status_code, r.json()["detail"]) == (409, "too_many_groups")
    # Uno que ya existe sigue valiendo.
    assert client.put(f"/conversations/{mine}/group", json={"group": "B"}, headers=user).status_code == 200
    assert client.post("/conversations/groups", json={"name": "B"}, headers=user).status_code == 201
