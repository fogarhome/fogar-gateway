"""Rutas de las herramientas de los aparatos (#480): catálogo, resultados, registro y perfiles."""

import gc
import json
import threading
import time
from datetime import UTC, datetime

import pytest
from sqlmodel import Session

from fogar_gateway.db.models import (
    ClientRecord,
    ConversationRecord,
    DeviceProfileRecord,
    ToolCallRecord,
)
from fogar_gateway.services import events as ev
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.tools import catalog as tools_catalog
from fogar_gateway.services.tools.catalog import ToolCatalog, ToolSpec
from tests.integration.conftest import ADMIN_TOKEN, CLIENT_ID, VALID_KEY
from tests.integration.test_auth import _add_user
from tests.integration.test_events_route import _read

TOOLS_SCOPES = ["conversations:read", "conversations:write", "tools:provide"]
ADMIN_SCOPES = ["conversations:read", "conversations:write", "home:read", "home:admin"]
BEARER = {"authorization": f"Bearer {VALID_KEY}"}
KNOWN = {"tv": frozenset({"tv_open", "tv_close"})}


class FakeCalls:
    def __init__(self) -> None:
        self.seen: list[tuple[str, str, dict]] = []
        self.accept = {"c1"}

    def resolve(self, client_id: str, call_id: str, body: dict) -> bool:
        self.seen.append((client_id, call_id, body))
        return call_id in self.accept


def _tool(name="tv_open", **extra) -> dict:
    return {"name": name, "description": "d", "input_schema": {"type": "object"}, **extra}


def _body(**extra) -> dict:
    return {"family": "tv", "tools": [_tool()], "profiles": [{"id": "tv:ana", "label": "Ana"}], **extra}


@pytest.fixture(autouse=True)
def short_streams(monkeypatch):
    monkeypatch.setattr(ev, "STREAM_MAX_S", 1.0)
    monkeypatch.setattr(ev, "KEEPALIVE_S", 0.2)


@pytest.fixture
def wired(client):
    app = client.app
    app.state.tool_catalog = ToolCatalog()
    app.state.tool_calls = FakeCalls()
    app.state.tools_known = lambda: KNOWN
    yield app
    for name in ("tool_catalog", "tool_calls", "tools_known"):
        delattr(app.state, name)


def _grant(db_engine, scopes: list[str], client_id: str = CLIENT_ID) -> None:
    with Session(db_engine) as s:
        rec = s.get(ClientRecord, client_id)
        rec.scopes = json.dumps(scopes)
        s.add(rec)
        s.commit()


@pytest.fixture
def tv(db_engine, wired):
    _grant(db_engine, TOOLS_SCOPES)


@pytest.fixture
def owner(db_engine):
    key = "key-owner"
    with Session(db_engine) as s:
        s.add(ClientRecord(id="owner-dev", name="Owner", key_hash=hash_key(key),
                           user_id=_add_user(db_engine, "sito", "owner"),
                           scopes=json.dumps(ADMIN_SCOPES)))
        s.commit()
    return {"authorization": f"Bearer {key}"}


@pytest.fixture
def member(db_engine):
    key = "key-member"
    with Session(db_engine) as s:
        s.add(ClientRecord(id="member-dev", name="Member", key_hash=hash_key(key),
                           user_id=_add_user(db_engine, "ana"),
                           scopes=json.dumps(["conversations:read", "conversations:write", "home:read"])))
        s.commit()
    return {"authorization": f"Bearer {key}"}


def _put(client, body=None, headers=BEARER):
    return client.put("/tools/catalog", json=_body() if body is None else body, headers=headers)


def _with_events(client, fn):
    """Corre `fn()` con un `/events` del aparato abierto."""
    with client.stream("GET", "/events", headers=BEARER) as stream:
        _read(stream.iter_lines(), until=lambda e: e["type"] == "ready")
        return fn()


def _profiles(db_engine) -> list[DeviceProfileRecord]:
    from sqlmodel import select

    with Session(db_engine) as s:
        return list(s.exec(select(DeviceProfileRecord)).all())


# ---------------------------------------------------------------- PUT /tools/catalog

def test_catalog_without_scope_403(client, wired):
    r = _put(client)
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"


def test_catalog_machine_403(client, wired):
    r = _put(client, headers={"x-admin-token": ADMIN_TOKEN})
    assert r.status_code == 403


def test_catalog_requires_open_events(client, tv):
    r = _put(client)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "events_not_open"


def test_catalog_ok_syncs_profiles(client, tv, db_engine):
    r = _with_events(client, lambda: _put(client))
    assert r.status_code == 200, r.text
    assert r.json() == {"warnings": []}
    assert [p.profile_id for p in _profiles(db_engine)] == ["tv:ana"]
    assert client.app.state.tool_catalog.catalog_of(CLIENT_ID).family == "tv"


def test_catalog_unknown_family_422(client, tv):
    r = _put(client, _body(family="nope"))
    assert r.status_code == 422
    d = r.json()["detail"]
    assert d["field"] == "family" and d["error"] == "unknown_tool"


def test_catalog_of_a_gateway_family_is_reserved_422(client, tv, db_engine):
    # `ha` is reserved even when the plugin knows it; a registered family is reserved too
    client.app.state.tools_known = lambda: {**KNOWN, "ha": frozenset({"ha_like"}), "cams": frozenset()}

    async def handler(call):
        return None

    spec = ToolSpec("cam_x", "d", {"type": "object"}, False, 5, "operate")
    client.app.state.tool_catalog.register_gateway_tool("cams", spec, handler)
    for family in ("ha", "cams"):
        r = _put(client, {"family": family, "tools": []})
        assert r.status_code == 422, r.text
        d = r.json()["detail"]
        assert d["code"] == "invalid_catalog" and d["field"] == "family" and d["error"] == "reserved"
    assert _profiles(db_engine) == []
    client.app.state.tools_known = lambda: KNOWN


def test_catalog_without_plugin_is_unknown_tool(client, tv):
    del client.app.state.tools_known
    r = _put(client)
    assert r.status_code == 422 and r.json()["detail"]["error"] == "unknown_tool"
    client.app.state.tools_known = lambda: KNOWN


def test_catalog_unknown_tool_422(client, tv):
    r = _put(client, _body(tools=[_tool("ghost")]))
    assert r.status_code == 422 and r.json()["detail"]["field"] == "tools[0].name"


def test_catalog_unknown_tools_are_noted_for_status_and_doctor(client, tv, monkeypatch):
    from types import SimpleNamespace

    noted: list[str] = []
    monkeypatch.setattr(client.app.state, "tool_link", SimpleNamespace(note_unknown=noted.extend))
    r = _put(client, _body(tools=[_tool("tv_open"), _tool("ghost"), _tool("raro!"), _tool("tv_x")]))
    assert r.status_code == 422
    assert noted == ["ghost", "tv_x"]  # solo nombres con forma de herramienta, y no los conocidos
    noted.clear()
    _put(client, _body(family="nope"))  # una familia que no existe no apunta nada
    assert noted == []


def test_catalog_not_an_object_422(client, tv):
    r = client.put("/tools/catalog", json=[1], headers=BEARER)
    assert r.status_code == 422


def test_catalog_inactive_device_refused_and_creates_no_profiles(client, tv, db_engine):
    with Session(db_engine) as s:
        rec = s.get(ClientRecord, CLIENT_ID)
        rec.is_active = False
        s.add(rec)
        s.commit()
    r = _put(client)
    assert r.status_code == 401
    assert _profiles(db_engine) == []


def _second_device(db_engine, user_id: str | None = None) -> dict:
    with Session(db_engine) as s:
        s.add(ClientRecord(id="other", name="Otra", key_hash=hash_key("k2"), user_id=user_id,
                           scopes=json.dumps(TOOLS_SCOPES)))
        s.commit()
    return {"authorization": "Bearer k2"}


def _put_with_events(client, headers, body=None):
    with client.stream("GET", "/events", headers=headers) as stream:
        _read(stream.iter_lines(), until=lambda e: e["type"] == "ready")
        return _put(client, body, headers=headers)


def test_nobody_takes_the_family_and_no_profiles_are_synced(client, tv, db_engine):
    h2 = _second_device(db_engine)
    assert _with_events(client, lambda: _put(client)).status_code == 200
    r = _put_with_events(client, h2, _body(profiles=[{"id": "tv:eve", "label": "Eve"}]))
    assert r.status_code == 200 and r.json() == {"warnings": ["family_in_use"]}
    registry = client.app.state.tool_catalog
    assert registry.catalog_of(CLIENT_ID) is not None  # sigue siendo suya (en la gracia)
    assert registry.catalog_of("other") is None
    assert [p.profile_id for p in _profiles(db_engine)] == ["tv:ana"]  # los del rechazado, no


def test_a_personal_device_cannot_declare_a_household_family(client, tv, db_engine):
    user = _add_user(db_engine, "ana")
    r = _put_with_events(client, _second_device(db_engine, user))
    assert r.status_code == 200 and r.json() == {"warnings": ["family_not_allowed"]}
    assert client.app.state.tool_catalog.catalog_of("other") is None
    assert _profiles(db_engine) == []


# ---------------------------------------------------------------- POST /tools/calls/{id}

def test_call_result_204_and_404(client, tv):
    r = client.post("/tools/calls/c1", json={"ok": True, "result": {"x": 1}}, headers=BEARER)
    assert r.status_code == 204 and r.content == b""
    assert client.app.state.tool_calls.seen[0] == (CLIENT_ID, "c1", {"ok": True, "result": {"x": 1}})
    r = client.post("/tools/calls/zzz", json={"ok": True}, headers=BEARER)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "call_not_found"


def test_call_result_scope_and_machine(client, wired):
    assert client.post("/tools/calls/c1", json={"ok": True}, headers=BEARER).status_code == 403
    r = client.post("/tools/calls/c1", json={"ok": True}, headers={"x-admin-token": ADMIN_TOKEN})
    assert r.status_code == 403


# ---------------------------------------------------------------- GET /home/tools/calls

def _calls(db_engine, n: int) -> None:
    with Session(db_engine) as s:
        for i in range(n):
            s.add(ToolCallRecord(at=datetime.now(UTC), tool=f"t{i}", outcome="ok", ms=i))
        s.commit()


def test_calls_log_pages(client, owner, db_engine):
    _calls(db_engine, 5)
    r = client.get("/home/tools/calls?limit=2", headers=owner)
    assert r.status_code == 200
    rows = r.json()
    assert [x["tool"] for x in rows] == ["t4", "t3"]
    r2 = client.get(f"/home/tools/calls?limit=2&before={rows[-1]['id']}", headers=owner)
    assert [x["tool"] for x in r2.json()] == ["t2", "t1"]
    assert len(client.get("/home/tools/calls", headers=owner).json()) == 5


def test_calls_log_masks_the_private_conversations_of_others_like_the_audit(client, owner, db_engine):
    ana = _add_user(db_engine, "ana-privada", "member")
    with Session(db_engine) as s:
        for conv_id, who in ("c-ana", ana), ("c-hogar", None):
            s.add(ConversationRecord(
                id=conv_id, client_id=CLIENT_ID, owner_user_id=who, agent="main",
                session_key=f"agent:main:{conv_id}", kind="created",
            ))
        for conv_id in ("c-ana", "c-hogar", "c-borrada"):
            s.add(ToolCallRecord(
                at=datetime.now(UTC), conversation_id=conv_id, tool=conv_id, outcome="ok", ms=1,
            ))
        s.commit()
    rows = {x["tool"]: x for x in client.get("/home/tools/calls", headers=owner).json()}
    assert rows["c-hogar"]["conversation_id"] == "c-hogar" and rows["c-hogar"]["masked"] is False
    for hidden in ("c-ana", "c-borrada"):  # la privada de otra y la que no se puede probar que no lo fuera
        assert rows[hidden]["conversation_id"] is None and rows[hidden]["masked"] is True
    # La máquina (el token de administración) las ve todas, como en `/home/audit`.
    seen = client.get("/home/tools/calls", headers={"x-admin-token": ADMIN_TOKEN}).json()
    assert {x["conversation_id"] for x in seen} == {"c-ana", "c-hogar", "c-borrada"}


@pytest.mark.parametrize("limit", [0, 201])
def test_calls_log_limit_bounds(client, owner, limit):
    assert client.get(f"/home/tools/calls?limit={limit}", headers=owner).status_code == 422


def test_calls_log_needs_admin(client, member):
    assert client.get("/home/tools/calls", headers=member).status_code == 403
    assert client.get("/home/tools/calls", headers={"x-admin-token": ADMIN_TOKEN}).status_code == 200


# ---------------------------------------------------------------- perfiles

@pytest.fixture
def profiled(client, tv, db_engine):
    assert _with_events(client, lambda: _put(client)).status_code == 200


def _url(profile="tv:ana") -> str:
    return f"/home/devices/{CLIENT_ID}/profiles/{profile}"


def test_profiles_list_and_link(client, profiled, owner, db_engine):
    r = client.get(f"/home/devices/{CLIENT_ID}/profiles", headers=owner)
    assert r.status_code == 200 and r.json()[0]["id"] == "tv:ana" and r.json()[0]["user"] is None
    uid = _add_user(db_engine, "luis")
    assert client.put(_url(), json={"user_id": uid}, headers=owner).status_code == 204
    assert client.get(f"/home/devices/{CLIENT_ID}/profiles", headers=owner).json()[0]["user"]["id"] == uid
    assert client.put(_url(), json={"user_id": None}, headers=owner).status_code == 204
    assert client.get(f"/home/devices/{CLIENT_ID}/profiles", headers=owner).json()[0]["user"] is None


def test_profile_errors(client, profiled, owner, db_engine):
    assert client.put(_url("tv:zz"), json={"user_id": None}, headers=owner).json()["detail"]["code"] == "profile_not_found"
    r = client.put(_url(), json={"user_id": "nobody"}, headers=owner)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_user"
    with Session(db_engine) as s:
        s.add(DeviceProfileRecord(client_id=CLIENT_ID, profile_id="tv:bea", label="Bea",
                                  seen_at=datetime.now(UTC)))
        s.commit()
    uid = _add_user(db_engine, "luis")
    assert client.put(_url(), json={"user_id": uid}, headers=owner).status_code == 204
    r = client.put(_url("tv:bea"), json={"user_id": uid}, headers=owner)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "profile_conflict"
    assert client.put("/home/devices/nope/profiles/tv:ana", json={"user_id": None},
                      headers=owner).status_code == 404


def test_profile_delete(client, profiled, owner):
    assert client.delete(_url(), headers=owner).status_code == 204
    r = client.delete(_url(), headers=owner)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "profile_not_found"


def test_member_cannot_link_profile(client, profiled, member, db_engine):
    uid = _add_user(db_engine, "luis")
    assert client.put(_url(), json={"user_id": uid}, headers=member).status_code == 403
    assert client.delete(_url(), headers=member).status_code == 403


def test_profiles_list_needs_admin(client, profiled, owner, db_engine):
    # Un aparato del hogar con solo home:read (una tablet) no ve a qué persona está enlazado cada perfil (spec l.155).
    with Session(db_engine) as s:
        s.add(ClientRecord(id="tablet", name="Tablet", key_hash=hash_key("k-tablet"),
                           scopes=json.dumps(["conversations:write", "home:read"])))
        s.commit()
    tablet = {"authorization": "Bearer k-tablet"}
    assert client.get("/home/devices", headers=tablet).status_code == 200  # sí lee el hogar
    assert client.get(f"/home/devices/{CLIENT_ID}/profiles", headers=tablet).status_code == 403
    assert client.get(f"/home/devices/{CLIENT_ID}/profiles", headers=owner).status_code == 200


# ---------------------------------------------------------------- GET /home/devices/{id}

def test_device_view_has_tools(client, tv, owner):
    assert client.get(f"/home/devices/{CLIENT_ID}", headers=owner).json()["tools"] is None

    def check():
        _put(client, _body(tools=[_tool(confirm=True)]))
        return client.get(f"/home/devices/{CLIENT_ID}", headers=owner).json()["tools"]

    tools = _with_events(client, check)
    # sin `level` declarado vale el suelo del gateway: `operate` para `tv_open`
    assert tools == {
        "family": "tv",
        "tools": [{"name": "tv_open", "confirm": True, "level": "operate", "enabled": True}],
        "online": True,
    }


# ---------------------------------------------------------------- ciclo de vida

def test_retire_drops_catalog(client, profiled, admin_headers):
    reg = client.app.state.tool_catalog
    assert reg.catalog_of(CLIENT_ID) is not None
    assert client.delete(f"/home/devices/{CLIENT_ID}", headers=admin_headers).status_code == 204
    assert reg.catalog_of(CLIENT_ID) is None


def test_rotate_key_drops_catalog(client, profiled, admin_headers):
    client.post(f"/home/devices/{CLIENT_ID}/rotate-key", headers=admin_headers)
    assert client.app.state.tool_catalog.catalog_of(CLIENT_ID) is None


def test_other_patch_only_starts_grace(client, profiled, admin_headers):
    reg = client.app.state.tool_catalog
    assert client.patch(f"/home/devices/{CLIENT_ID}", json={"allowed_agents": ["main"]},
                        headers=admin_headers).status_code == 200
    assert reg.catalog_of(CLIENT_ID) is not None  # sigue, en la gracia
    assert reg.provider_of("tv_open", time.monotonic())[2] is False
    assert reg.provider_of("tv_open", time.monotonic() + 60) is None


def test_events_close_marks_offline(client, tv, monkeypatch):
    """Closing the last `/events` puts the tools in the reconnect grace (#480).

    #565: the grace is judged at the instant `disconnected` recorded, never with a later wall clock
    that could already be past `GRACE_S`."""
    reg = client.app.state.tool_catalog
    gone = threading.Event()
    real = reg.disconnected

    def disconnected(client_id, now):
        real(client_id, now)
        gone.set()

    monkeypatch.setattr(reg, "disconnected", disconnected)
    _with_events(client, lambda: _put(client))  # on exit the stream closes
    assert gone.wait(timeout=30), "/events never reported the device as gone"
    gone_at = reg._entries[CLIENT_ID].gone_at
    assert gone_at is not None
    found = reg.provider_of("tv_open", gone_at)  # the instant it went away: in the grace
    assert found is not None and found[2] is False
    assert reg.provider_of("tv_open", gone_at + tools_catalog.GRACE_S + 1) is None  # then gone


def test_events_closed_while_a_ping_is_being_sent_marks_offline(client, tv):
    """The client goes away while the stream is suspended in a `yield` (a ping nobody reads): the
    device goes offline right then, not whenever the garbage collector finds the generator."""
    def put_and_let_a_ping_block():
        assert _put(client).status_code == 200
        time.sleep(ev.KEEPALIVE_S * 2)

    gc.disable()
    try:
        _with_events(client, put_and_let_a_ping_block)
        assert not client.app.state.events.device(CLIENT_ID).connected
        assert client.app.state.tool_catalog._entries[CLIENT_ID].gone_at is not None
    finally:
        gc.enable()


# ---------------------------------------------------------------- revisión

def test_events_closed_during_sync_is_409_and_not_registered(client, tv, monkeypatch):
    from fogar_gateway.services.tools import store

    real = store.sync_profiles

    def closing(*args, **kwargs):
        real(*args, **kwargs)
        device = client.app.state.events.device(CLIENT_ID)
        for lst in list(device._listeners):
            device._listeners.discard(lst)  # el último /events se cierra durante el await

    monkeypatch.setattr(store, "sync_profiles", closing)
    r = _with_events(client, lambda: _put(client))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "events_not_open"
    assert client.app.state.tool_catalog.catalog_of(CLIENT_ID) is None


def test_call_result_bad_body_is_invalid_body(client, tv):
    r = client.post("/tools/calls/c1", json=[1], headers=BEARER)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_body"


def test_admin_cannot_touch_owner_personal_device_profiles(client, wired, db_engine, owner):
    key = "key-admin"
    with Session(db_engine) as s:
        s.add(ClientRecord(id="admin-dev", name="Admin", key_hash=hash_key(key),
                           user_id=_add_user(db_engine, "root", "admin"),
                           scopes=json.dumps(ADMIN_SCOPES)))
        s.commit()
    admin = {"authorization": f"Bearer {key}"}
    base = "/home/devices/owner-dev/profiles"
    assert client.get(base, headers=admin).status_code == 403
    assert client.put(f"{base}/tv:ana", json={"user_id": None}, headers=admin).status_code == 403
    assert client.delete(f"{base}/tv:ana", headers=admin).status_code == 403
    assert client.get(base, headers=owner).status_code == 200
