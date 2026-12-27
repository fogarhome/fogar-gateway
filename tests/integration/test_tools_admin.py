# ruff: noqa: F811 — los fixtures se importan de test_tools_routes
"""Lo que decide un admin de las herramientas: activarlas o desactivarlas por aparato y qué aparato
del hogar tiene cada familia del hogar (persistente, reasignable, se libera al retirar)."""

import json

import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import (
    AuditEventRecord,
    ClientRecord,
    DisabledToolRecord,
    ToolFamilyRecord,
)
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.tools import store as tools_store
from tests.integration.conftest import ADMIN_TOKEN, CLIENT_ID
from tests.integration.test_tools_routes import (  # noqa: F401 — fixtures
    TOOLS_SCOPES,
    _body,
    _put,
    _put_with_events,
    _tool,
    _with_events,
    member,
    owner,
    short_streams,
    tv,
    wired,
)

MACHINE = {"x-admin-token": ADMIN_TOKEN}


def _families(db_engine) -> list[tuple[str, str | None, bool]]:
    with Session(db_engine) as s:
        return [(r.family, r.client_id, r.assigned) for r in s.exec(select(ToolFamilyRecord))]


def _disabled(db_engine) -> set[tuple[str, str]]:
    with Session(db_engine) as s:
        return {(r.client_id, r.tool) for r in s.exec(select(DisabledToolRecord))}


def _audit(db_engine, action: str) -> list[AuditEventRecord]:
    with Session(db_engine) as s:
        return list(s.exec(select(AuditEventRecord).where(AuditEventRecord.action == action)))


@pytest.fixture
def sala(db_engine):
    """Otro aparato del hogar que ofrece herramientas."""
    with Session(db_engine) as s:
        s.add(ClientRecord(id="sala", name="Sala", key_hash=hash_key("key-sala"),
                           scopes=json.dumps(TOOLS_SCOPES)))
        s.commit()
    return "sala"


# ------------------------------------------------------- herramientas on/off por aparato

def _switch(client, headers, tool="tv_open", enabled=False, device=CLIENT_ID):
    return client.put(f"/home/devices/{device}/tools/{tool}", json={"enabled": enabled}, headers=headers)


def test_an_admin_disables_a_tool_and_it_is_not_offered(client, tv, owner, db_engine):
    def flow():
        assert _put(client, _body(tools=[_tool(), _tool("tv_close")])).status_code == 200
        assert _switch(client, owner).status_code == 204
        return client.get(f"/home/devices/{CLIENT_ID}", headers=owner).json()["tools"]

    tools = _with_events(client, flow)
    assert {t["name"]: t["enabled"] for t in tools["tools"]} == {"tv_open": False, "tv_close": True}
    assert _disabled(db_engine) == {(CLIENT_ID, "tv_open")}
    catalog = client.app.state.tool_catalog
    assert {s.name: s.enabled for _, s, _ in catalog.snapshot(0.0)} == {
        "tv_open": False, "tv_close": True,
    }
    [row] = _audit(db_engine, "home.devices.tools.set")
    assert (row.effect, row.resource_id, row.target) == ("allow", CLIENT_ID, "tv_open")
    assert json.loads(row.detail) == {"active": False}
    # Repetir no cambia nada ni deja otra fila; reactivarla, sí.
    assert _switch(client, owner).status_code == 204
    assert len(_audit(db_engine, "home.devices.tools.set")) == 1
    assert _switch(client, owner, enabled=True).status_code == 204
    assert _disabled(db_engine) == set() and len(_audit(db_engine, "home.devices.tools.set")) == 2
    assert all(s.enabled for _, s, _ in catalog.snapshot(0.0))


def test_tool_switch_mirrors_the_db_after_its_commit(client, tv, owner, db_engine, monkeypatch):
    from sqlalchemy import event

    real = tools_store.set_tool_enabled

    def other_admin_right_after(session, client_id, tool, enabled):
        def flip(_):  # otro admin la vuelve a activar justo después de nuestro commit
            with Session(db_engine) as s:
                real(s, client_id, tool, True)
                s.commit()
        event.listen(session, "after_commit", flip, once=True)
        return real(session, client_id, tool, enabled)

    monkeypatch.setattr(tools_store, "set_tool_enabled", other_admin_right_after)
    _with_events(client, lambda: _put(client, _body(tools=[_tool()])))
    assert _switch(client, owner).status_code == 204
    assert _disabled(db_engine) == set()  # ganó el otro admin
    catalog = client.app.state.tool_catalog
    assert [s.enabled for _, s, _ in catalog.snapshot(0.0)] == [True]  # y la memoria lo refleja


def test_tool_switch_is_admin_only_and_validated(client, tv, owner, member, db_engine):
    r = _switch(client, member)
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"
    assert _switch(client, owner, tool="no vale").status_code == 422
    r = client.put(f"/home/devices/{CLIENT_ID}/tools/tv_open", json={"enabled": "no"}, headers=owner)
    assert r.status_code == 422
    assert _switch(client, owner, device="no-existe").status_code == 404
    assert _switch(client, MACHINE).status_code == 204  # la máquina también
    assert _disabled(db_engine) == {(CLIENT_ID, "tv_open")}


# ------------------------------------------------------- familias del hogar

def test_the_first_to_declare_a_household_family_keeps_it_stored(client, tv, db_engine):
    assert _with_events(client, lambda: _put(client)).json() == {"warnings": []}
    assert _families(db_engine) == [("tv", CLIENT_ID, False)]
    assert client.app.state.tool_catalog.owner_of("tv") == CLIENT_ID


def test_a_stored_owner_wins_over_whoever_comes_first(client, tv, db_engine, sala):
    # Tras un reinicio (el catálogo se carga de la BD) la familia es de quien estaba guardado.
    with Session(db_engine) as s:
        s.add(ToolFamilyRecord(home_id="home", family="tv", client_id="sala"))
        s.commit()
    client.app.state.tool_catalog.load({"tv": "sala"}, {})
    r = _with_events(client, lambda: _put(client))
    assert r.json() == {"warnings": ["family_in_use"]}
    assert _families(db_engine) == [("tv", "sala", False)]


def test_an_admin_reassigns_the_household_family(client, tv, owner, db_engine, sala):
    assert _with_events(client, lambda: _put(client)).json() == {"warnings": []}
    catalog = client.app.state.tool_catalog
    r = client.put("/home/tools/families/tv", json={"device_id": "sala"}, headers=owner)
    assert r.status_code == 200, r.text
    assert r.json() == {"family": "tv", "device_id": "sala", "assigned": True}
    assert _families(db_engine) == [("tv", "sala", True)]
    assert catalog.owner_of("tv") == "sala"
    assert catalog.catalog_of(CLIENT_ID) is None  # la anterior deja de servirla al momento
    assert _with_events(client, lambda: _put(client)).json() == {"warnings": ["family_in_use"]}
    [row] = _audit(db_engine, "tools.families.assign")
    assert (row.resource_type, row.resource_id, row.target) == ("tool_family", "tv", "sala")
    got = client.get("/home/tools/families", headers=owner).json()
    assert got == [{"family": "tv", "device_id": "sala", "assigned": True}]
    # Libre = vacante: nadie la toma (tampoco la que la tuvo) hasta que un admin la asigne.
    r = client.put("/home/tools/families/tv", json={"device_id": None}, headers=owner)
    assert r.status_code == 200 and _families(db_engine) == [("tv", None, False)]
    assert _with_events(client, lambda: _put(client)).json() == {"warnings": ["family_in_use"]}
    assert _families(db_engine) == [("tv", None, False)]


def test_only_an_active_unretired_device_claims_a_family(db_engine, sala):
    from datetime import UTC, datetime

    def set_sala(**values):
        with Session(db_engine) as s:
            rec = s.get(ClientRecord, "sala")
            for k, v in values.items():
                setattr(rec, k, v)
            s.add(rec)
            s.commit()

    # El INSERT del reclamo comprueba el aparato en la misma sentencia: retirado o desactivado
    # (entre la ruta y el reclamo) no deja fila.
    set_sala(is_active=False, retired_at=datetime.now(UTC))
    assert tools_store.claim_family("home", "tv", "sala") == (False, None)
    set_sala(retired_at=None)
    assert tools_store.claim_family("home", "tv", "sala") == (False, None)
    assert _families(db_engine) == []
    set_sala(is_active=True)
    assert tools_store.claim_family("home", "tv", "sala") == (True, "sala")
    # Quien llega después recibe lo que hay en la BD, no a sí mismo.
    assert tools_store.claim_family("home", "tv", CLIENT_ID) == (True, "sala")
    assert _families(db_engine) == [("tv", "sala", False)]


def test_assigning_notices_that_a_device_claimed_it_meanwhile(
    client, tv, owner, db_engine, sala, monkeypatch
):
    from fogar_gateway.api import home_routes

    real = home_routes.write_lock

    def claimed_just_before(session):
        assert tools_store.claim_family("home", "tv", CLIENT_ID) == (True, CLIENT_ID)
        real(session)

    monkeypatch.setattr(home_routes, "write_lock", claimed_just_before)
    r = client.put("/home/tools/families/tv", json={"device_id": sala}, headers=owner)
    assert (r.status_code, r.json()["detail"]) == (409, "device_changed")
    assert _families(db_engine) == [("tv", CLIENT_ID, False)] and _audit(db_engine, "tools.families.assign") == []
    r = client.put("/home/tools/families/tv", json={"device_id": sala}, headers=owner)  # otra vez, sobre su fila
    assert r.status_code == 200 and _families(db_engine) == [("tv", "sala", True)]


def test_family_assignment_rules(client, tv, owner, member, db_engine):
    assert client.put("/home/tools/families/tv", json={"device_id": CLIENT_ID}, headers=member).status_code == 403
    assert client.get("/home/tools/families", headers=member).status_code == 403
    r = client.put("/home/tools/families/notes", json={"device_id": CLIENT_ID}, headers=owner)
    assert r.status_code == 404 and r.json()["detail"] == {"code": "family_not_found"}
    r = client.put("/home/tools/families/tv", json={"device_id": "owner-dev"}, headers=owner)
    assert r.status_code == 422 and r.json()["detail"] == {"code": "family_not_allowed"}  # personal
    assert client.put("/home/tools/families/tv", json={"device_id": "nadie"}, headers=owner).status_code == 404
    # Un aparato que no podría servirla: desactivado o sin `tools:provide`.
    with Session(db_engine) as s:
        s.add(ClientRecord(id="mudo", name="Mudo", key_hash=hash_key("key-mudo"),
                           scopes=json.dumps(["conversations:read"])))
        s.add(ClientRecord(id="apagado", name="Apagado", key_hash=hash_key("key-apagado"),
                           is_active=False, scopes=json.dumps(TOOLS_SCOPES)))
        s.commit()
    for device in ("mudo", "apagado"):
        r = client.put("/home/tools/families/tv", json={"device_id": device}, headers=owner)
        assert r.status_code == 422 and r.json()["detail"] == {"code": "device_cannot_provide"}
    assert client.put("/home/tools/families/tv", json={}, headers=owner).status_code == 422
    assert _families(db_engine) == [] and _audit(db_engine, "tools.families.assign") == []


def test_retiring_the_owner_leaves_the_family_vacant(client, tv, owner, db_engine, sala):
    assert _with_events(client, lambda: _put(client)).json() == {"warnings": []}
    assert _switch(client, owner).status_code == 204
    assert client.delete(f"/home/devices/{CLIENT_ID}", headers=owner).status_code == 204
    assert _families(db_engine) == [("tv", None, False)] and _disabled(db_engine) == set()
    catalog = client.app.state.tool_catalog
    assert catalog.owner_of("tv") is None and catalog._disabled == {}
    # Vacante: otra pantalla del hogar que declare `tv` no se la queda ni recibe llamadas, tampoco
    # tras reiniciar (el catálogo se carga de la BD).
    sala_h = {"authorization": "Bearer key-sala"}
    for _ in range(2):
        assert _put_with_events(client, sala_h).json() == {"warnings": ["family_in_use"]}
        assert catalog.catalog_of("sala") is None and catalog.provider_of("tv_open", 0.0) is None
        assert _families(db_engine) == [("tv", None, False)]
        catalog.load(*tools_store.load_settings())
    # Hasta que un admin se la da.
    r = client.put("/home/tools/families/tv", json={"device_id": sala}, headers=owner)
    assert r.status_code == 200 and _families(db_engine) == [("tv", "sala", True)]
    assert _put_with_events(client, sala_h).json() == {"warnings": []}


def test_leaving_the_family_free_cuts_the_owner_events(client, tv, owner, db_engine, monkeypatch):
    from fogar_gateway.api import home_routes

    closed: list[str] = []
    monkeypatch.setattr(home_routes, "close_client_events", lambda app, cid: closed.append(cid))
    assert _with_events(client, lambda: _put(client)).json() == {"warnings": []}
    r = client.put("/home/tools/families/tv", json={"device_id": None}, headers=owner)
    assert r.status_code == 200 and closed == [CLIENT_ID]  # vuelve a declarar y ya no la tiene
    assert client.app.state.tool_catalog.catalog_of(CLIENT_ID) is None


def test_deactivating_the_owner_keeps_the_family(client, tv, owner, db_engine):
    assert _with_events(client, lambda: _put(client)).json() == {"warnings": []}
    r = client.patch(f"/home/devices/{CLIENT_ID}", json={"is_active": False}, headers=owner)
    assert r.status_code == 200
    assert _families(db_engine) == [("tv", CLIENT_ID, False)]
    assert client.app.state.tool_catalog.owner_of("tv") == CLIENT_ID
