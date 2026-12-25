"""`installation_id` en `POST /pair`: el mismo aparato, emparejado otra vez, es el mismo; otro aparato
es otro, con otro nombre. El identificador no da acceso a nada."""

import json
import logging

import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import AuditEventRecord, ConversationRecord, HomeRecord
from fogar_gateway.main import app
from fogar_gateway.services import device_feed
from fogar_gateway.services.auth import hash_key
from tests.integration.test_pairing import (  # noqa: F401 — `http` y `make_client` son fixtures
    ADMIN,
    _open,
    _rows,
    _wrong,
    http,
    make_client,
)

TV = "tele-1_" * 6
OTHER = "b" * 32
SCREEN = {"name": "Salón", "client_type": "screen"}


def _pair(http, installation_id=TV, template=None, **body):  # noqa: F811
    code = _open(http, **(SCREEN if template is None else template))["code"]
    r = http.post("/pair", json={"code": code, **SCREEN, "installation_id": installation_id, **body})
    assert r.status_code == 201, r.text
    return r.json()


def _one(db_engine):
    (row,) = _rows(db_engine)
    return row


@pytest.mark.parametrize("before", ["active", "retired", "disabled"])
def test_pairing_again_is_the_same_device(http, db_engine, monkeypatch, before):  # noqa: F811
    first = _pair(http)
    path = f"/home/devices/{first['client_id']}"
    assert http.patch(path, json={"name": "Tele grande", "tts_speed": 1.2}, headers=ADMIN).status_code == 200
    with Session(db_engine) as s:
        s.add(ConversationRecord(id="c1", client_id=first["client_id"], agent="main", session_key="k1", kind="created"))
        s.commit()
    if before == "retired":
        assert http.delete(path, headers=ADMIN).status_code == 204
    elif before == "disabled":
        assert http.patch(path, json={"is_active": False}, headers=ADMIN).status_code == 200
    cut: list[str] = []
    seen: list[dict] = []

    class FakeBridge:
        def revoke(self) -> None:
            cut.append("cut")

    monkeypatch.setattr(app.state.client_registry, "for_client", lambda cid: [FakeBridge()], raising=False)
    monkeypatch.setattr(device_feed, "publish", lambda _app, data, personal: seen.append(data))
    second = _pair(http)

    assert second["client_id"] == first["client_id"] and second["token"] != first["token"]
    row = _one(db_engine)
    assert row.key_hash == hash_key(second["token"])  # la clave de antes ya no vale
    assert row.is_active and row.retired_at is None
    assert (row.name, row.tts_speed) == ("Tele grande", 1.2) and second["name"] == "Tele grande"
    assert cut == ["cut"]
    assert [e["type"] for e in seen] == ["device_added" if before == "retired" else "device_updated"]
    with Session(db_engine) as s:
        assert s.get(ConversationRecord, "c1").client_id == second["client_id"]
        audit = s.exec(select(AuditEventRecord).where(AuditEventRecord.action == "pairing.redeem")).all()
    assert [a.resource_id for a in audit] == [first["client_id"]] * 2


def test_another_device_is_another_one_with_its_own_name(http, db_engine):  # noqa: F811
    names = [_pair(http)["name"], _pair(http, OTHER)["name"], _pair(http, None)["name"]]
    assert names == ["Salón", "Salón 2", "Salón 3"]
    assert {r.client_type for r in _rows(db_engine)} == {"screen"} and len(_rows(db_engine)) == 3


def test_the_name_of_a_retired_device_is_free(http):  # noqa: F811
    first = _pair(http)
    assert http.delete(f"/home/devices/{first['client_id']}", headers=ADMIN).status_code == 204
    assert _pair(http, OTHER)["name"] == "Salón"


def test_another_type_does_not_inherit_the_device(http, db_engine):  # noqa: F811
    first = _pair(http)
    other = _pair(http, template={"client_type": "esp32"})
    assert other["client_id"] != first["client_id"] and len(_rows(db_engine)) == 2


def test_the_code_decides_agents_and_scopes_again(http, db_engine):  # noqa: F811
    _pair(http, template={**SCREEN, "default_agent": "main", "scopes": ["conversations:write", "home:control"]})
    _pair(http, template={**SCREEN, "allowed_agents": ["kids"], "scopes": ["conversations:write"]})
    row = _one(db_engine)
    assert (json.loads(row.allowed_agents), row.default_agent) == (["kids"], None)
    assert "home:control" not in row.scopes
    _pair(http)  # el código no habla de agentes: no quita el límite
    assert json.loads(_one(db_engine).allowed_agents) == ["kids"]


def test_the_id_without_a_code_does_nothing(http, db_engine):  # noqa: F811
    _pair(http)
    before = _one(db_engine).model_dump()
    code = _open(http, **SCREEN)["code"]
    r = http.post("/pair", json={"code": _wrong(code), "installation_id": TV, **SCREEN})
    assert r.status_code == 400 and _one(db_engine).model_dump() == before
    assert http.post("/pair", json={"code": code, "installation_id": "corto"}).status_code == 422


def test_a_retired_device_comes_back_without_the_notices(http, db_engine):  # noqa: F811
    first = _pair(http)
    assert http.patch("/home", json={"notify_client_id": first["client_id"]}, headers=ADMIN).status_code == 200
    http.delete(f"/home/devices/{first['client_id']}", headers=ADMIN)
    _pair(http)
    with Session(db_engine) as s:
        assert s.get(HomeRecord, "home").notify_client_id is None


def test_the_id_is_never_shown_or_logged(http, db_engine, caplog):  # noqa: F811
    with caplog.at_level(logging.DEBUG):
        body = _pair(http)
        listed = http.get("/home/devices", headers=ADMIN).text
    with Session(db_engine) as s:
        audit = " ".join(str(a.model_dump()) for a in s.exec(select(AuditEventRecord)).all())
    assert TV not in json.dumps(body) + listed + caplog.text + audit
