"""Registro de llamadas y perfiles personales de las herramientas (#480): `services/tools/store.py`."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlmodel import Session, SQLModel, create_engine, select

from fogar_gateway.api.home_routes import create_client_record, retire_client
from fogar_gateway.db import database
from fogar_gateway.db.models import (
    DEFAULT_HOME_ID,
    ClientRecord,
    DeviceProfileRecord,
    MembershipRecord,
    ToolCallRecord,
    UserRecord,
)
from fogar_gateway.models.admin_schemas import ClientCreate
from fogar_gateway.services.authz import Actor
from fogar_gateway.services.tools import store
from fogar_gateway.services.tools.catalog import DeviceProfile

HOME = DEFAULT_HOME_ID
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
SYSTEM = Actor("system", "owner", None, None, None, frozenset(), "http", "t")  # ve todos los ids


@pytest.fixture()
def engine(monkeypatch, tmp_path):
    eng = create_engine(
        f"sqlite:///{tmp_path / 'gateway.db'}", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(eng)
    monkeypatch.setattr(database, "_engine", eng)
    yield eng
    eng.dispose()


def _device(engine, client_id: str, name: str) -> None:
    with Session(engine) as s:
        s.add(ClientRecord(id=client_id, name=name, key_hash=f"h-{client_id}"))
        s.commit()


def _user(engine, user_id: str, name: str, *, member: bool = True, active: bool = True) -> None:
    with Session(engine) as s:
        s.add(UserRecord(
            id=user_id, username=user_id, display_name=name, password_hash="x", is_active=active
        ))
        s.flush()
        if member:
            s.add(MembershipRecord(user_id=user_id, home_id=HOME, role="member"))
        s.commit()


def _call_at(engine, at: datetime, tool: str = "tv_play") -> None:
    with Session(engine) as s:
        s.add(ToolCallRecord(at=at, tool=tool, outcome="ok"))
        s.commit()


def _role(engine, user_id: str, role: str) -> None:
    with Session(engine) as s:
        m = s.get(MembershipRecord, (user_id, HOME))
        m.role = role
        s.add(m)
        s.commit()


def _origin(engine, client_id: str, scopes: str, *, user_id: str | None = None, active: bool = True):
    with Session(engine) as s:
        s.add(ClientRecord(
            id=client_id, name=client_id, key_hash=f"h-{client_id}", user_id=user_id,
            scopes=scopes, is_active=active,
        ))
        s.commit()


def test_turn_identity_reads_the_role_of_now_and_the_origin_scopes(engine):
    _user(engine, "ana", "Ana")
    _role(engine, "ana", "admin")
    _origin(engine, "phone", '["conversations:write", "home:admin", "tools:provide"]', user_id="ana")
    role, scopes = store.turn_identity(HOME, "ana", "phone")
    assert role == "admin" and "home:admin" in scopes
    _role(engine, "ana", "member")  # le bajan el rol: se ve en la siguiente lectura
    role, scopes = store.turn_identity(HOME, "ana", "phone")
    assert role == "member" and "home:admin" not in scopes  # y el tope recorta sus aparatos


def test_turn_identity_without_an_owner_or_with_a_dead_origin(engine):
    _user(engine, "ana", "Ana")
    _user(engine, "baja", "Baja", active=False)
    _user(engine, "fuera", "Fuera", member=False)
    _origin(engine, "off", '["home:admin"]', active=False)
    assert store.turn_identity(HOME, "baja", "x") is None  # inactiva
    assert store.turn_identity(HOME, "fuera", "x") is None  # no es del hogar
    assert store.turn_identity(HOME, "nadie", "x") is None
    assert store.turn_identity(HOME, "ana", "no-existe") == ("member", frozenset())
    assert store.turn_identity(HOME, "ana", "off") == ("member", frozenset())  # sin scopes, nunca de más


def test_turn_identity_the_origin_device_must_be_the_owners_or_the_homes(engine):
    _user(engine, "ana", "Ana")
    _user(engine, "bea", "Bea")
    _role(engine, "ana", "admin")
    scopes = '["conversations:write", "home:admin"]'
    _origin(engine, "ana-phone", scopes, user_id="ana")
    _origin(engine, "bea-phone", scopes, user_id="bea")
    _origin(engine, "tele", '["conversations:write"]')  # del hogar: sin persona
    # el personal de otra persona no presta sus scopes a la conversación de Ana
    assert store.turn_identity(HOME, "ana", "bea-phone") == ("admin", frozenset())
    role, own = store.turn_identity(HOME, "ana", "ana-phone")
    assert role == "admin" and "home:admin" in own
    # uno del hogar vale (la tele de la sala): sus scopes de hogar, nunca `home:admin`
    role, home_scopes = store.turn_identity(HOME, "ana", "tele")
    assert role == "admin" and "home:admin" not in home_scopes


def test_actor_now_is_who_approved_with_the_role_of_now(engine):
    _user(engine, "ana", "Ana")
    _role(engine, "ana", "admin")
    _origin(engine, "phone", '["conversations:write", "home:admin"]', user_id="ana")
    _origin(engine, "tele", '["conversations:write"]')
    then = Actor("person", "admin", HOME, "ana", "phone", frozenset({"home:admin"}), "http", "r1")
    assert "home:admin" in store.actor_now(then).scopes and store.actor_now(then).role == "admin"
    _role(engine, "ana", "member")
    now = store.actor_now(then)
    assert (now.role, now.trace_id) == ("member", "r1") and "home:admin" not in now.scopes
    machine = Actor("system", "owner", None, None, None, frozenset(), "http", "r2")
    assert store.actor_now(machine) is machine
    tele = Actor("unknown", "member", HOME, None, "tele", frozenset(), "http", "r3")
    assert store.actor_now(tele).scopes >= {"conversations:write"}
    # Ya no puede entrar: no aprueba nada.
    for model, key in ((ClientRecord, "phone"), (UserRecord, "ana")):
        with Session(engine) as s:
            row = s.get_one(model, key)
            row.is_active = False
            s.commit()
        assert store.actor_now(then) is None
        with Session(engine) as s:
            s.get_one(model, key).is_active = True
            s.commit()
    assert store.actor_now(replace(then, device_id="nadie")) is None


def test_turn_identity_unknown_role_is_member(engine):
    _user(engine, "ana", "Ana")
    _role(engine, "ana", "superuser")
    assert store.turn_identity(HOME, "ana", "x")[0] == "member"


def test_record_and_list_calls_newest_first(engine):
    _device(engine, "tv", "Tele")
    _user(engine, "ana", "Ana")
    store.record_call(
        conversation_id="c1", user_id="ana", provider_client_id="tv", tool="tv_play",
        outcome="ok", ms=120,
    )
    store.record_call(
        conversation_id=None, user_id=None, provider_client_id=None, tool="tv_stop",
        outcome="device_offline", ms=None,
    )
    rows = store.list_calls(SYSTEM, None, 10)
    assert [r["tool"] for r in rows] == ["tv_stop", "tv_play"]
    assert rows[1]["device"] == {"id": "tv", "name": "Tele"}
    assert rows[1]["user"] == {"id": "ana", "name": "Ana"}
    assert rows[1]["ms"] == 120 and rows[1]["at"].tzinfo is not None
    assert rows[0]["device"] is None and rows[0]["user"] is None
    page = store.list_calls(SYSTEM, rows[0]["id"], 10)
    assert [r["tool"] for r in page] == ["tv_play"]
    assert len(store.list_calls(SYSTEM, None, 1)) == 1


def test_a_gateway_tool_call_shows_the_gateway_not_a_missing_device(engine):
    store.record_call(
        conversation_id=None, user_id=None, provider_client_id="gateway", tool="ha_state",
        outcome="ok", ms=3,
    )
    assert store.list_calls(SYSTEM, None, 10)[0]["device"] == {"id": "gateway", "name": "Gateway"}


def test_the_gateway_provider_id_is_reserved_for_clients(engine):
    with Session(engine) as s, pytest.raises(ValueError):
        create_client_record(s, ClientCreate(name="x"), client_id="gateway")


def test_prune_days_and_rows(engine, monkeypatch):
    _call_at(engine, NOW - timedelta(days=store.CALLS_KEEP_DAYS + 1), "old")
    _call_at(engine, NOW - timedelta(days=1), "new")
    assert store.prune(NOW) == 1
    assert [r["tool"] for r in store.list_calls(SYSTEM, None, 10)] == ["new"]
    monkeypatch.setattr(store, "CALLS_KEEP_ROWS", 2)
    for i in range(4):
        _call_at(engine, NOW, f"t{i}")
    assert store.prune(NOW) == 3
    assert [r["tool"] for r in store.list_calls(SYSTEM, None, 10)] == ["t3", "t2"]


def test_sync_keeps_missing_profiles(engine):
    _device(engine, "tv", "Tele")
    t1, t2 = NOW, NOW + timedelta(minutes=5)
    store.sync_profiles(
        "tv", [DeviceProfile("netflix:ana", "Ana"), DeviceProfile("netflix:leo", "Leo")], t1
    )
    store.sync_profiles("tv", [DeviceProfile("netflix:ana", "Ana M.")], t2)
    rows = {r["id"]: r for r in store.list_profiles("tv")}
    assert set(rows) == {"netflix:ana", "netflix:leo"}
    assert rows["netflix:ana"]["label"] == "Ana M." and rows["netflix:ana"]["present"] is True
    assert rows["netflix:leo"]["present"] is False and rows["netflix:leo"]["user"] is None
    assert rows["netflix:leo"]["seen_at"] == t1
    assert store.list_profiles("otro") == []


def test_sync_keeps_links(engine):
    _device(engine, "tv", "Tele")
    _user(engine, "ana", "Ana")
    store.sync_profiles("tv", [DeviceProfile("netflix:ana", "Ana")], NOW)
    store.link_profile("tv", "netflix:ana", "ana")
    store.sync_profiles("tv", [DeviceProfile("netflix:ana", "Ana 2")], NOW)
    assert store.profile_for("tv", "ana") == "netflix:ana"
    assert store.list_profiles("tv")[0]["user"] == {"id": "ana", "name": "Ana"}


def test_link_conflict_same_prefix(engine):
    _device(engine, "tv", "Tele")
    _user(engine, "ana", "Ana")
    _user(engine, "leo", "Leo")
    store.sync_profiles(
        "tv",
        [DeviceProfile("netflix:a", "A"), DeviceProfile("netflix:b", "B"),
         DeviceProfile("spotify:a", "A")],
        NOW,
    )
    store.link_profile("tv", "netflix:a", "ana")
    with pytest.raises(store.ProfileConflict):
        store.link_profile("tv", "netflix:b", "ana")
    store.link_profile("tv", "netflix:a", "ana")  # el mismo, idempotente
    store.link_profile("tv", "spotify:a", "ana")  # otra familia
    store.link_profile("tv", "netflix:b", "leo")  # otra persona
    store.link_profile("tv", "netflix:a", None)  # desenlazar
    assert store.profile_for("tv", "ana") == "spotify:a"
    with pytest.raises(store.ProfileNotFound):
        store.link_profile("tv", "netflix:zzz", "ana")


def test_link_invalid_user(engine):
    _device(engine, "tv", "Tele")
    _user(engine, "out", "Fuera", member=False)
    _user(engine, "off", "Baja", active=False)
    store.sync_profiles("tv", [DeviceProfile("netflix:a", "A")], NOW)
    for who in ("out", "off", "nadie"):
        with pytest.raises(store.InvalidUser):
            store.link_profile("tv", "netflix:a", who)


def test_delete_profile(engine):
    _device(engine, "tv", "Tele")
    store.sync_profiles("tv", [DeviceProfile("netflix:a", "A")], NOW)
    assert store.delete_profile("tv", "netflix:a") is True
    assert store.delete_profile("tv", "netflix:a") is False


def test_user_delete_unlinks_profile(engine):
    _device(engine, "tv", "Tele")
    _user(engine, "ana", "Ana")
    store.sync_profiles("tv", [DeviceProfile("netflix:a", "A")], NOW)
    store.link_profile("tv", "netflix:a", "ana")
    with Session(engine) as s:
        assert s.exec(text("PRAGMA foreign_keys")).scalar() == 1
        s.delete(s.get(UserRecord, "ana"))
        s.commit()
    (row,) = store.list_profiles("tv")
    assert row["id"] == "netflix:a" and row["user"] is None


def test_retire_client_deletes_profiles(engine):
    _device(engine, "tv", "Tele")
    _device(engine, "otra", "Otra")
    store.sync_profiles("tv", [DeviceProfile("netflix:a", "A")], NOW)
    store.sync_profiles("otra", [DeviceProfile("netflix:a", "A")], NOW)
    with Session(engine) as s:
        retire_client(s, s.get(ClientRecord, "tv"))
    with Session(engine) as s:
        left = s.exec(select(DeviceProfileRecord.client_id)).all()
    assert left == ["otra"]
