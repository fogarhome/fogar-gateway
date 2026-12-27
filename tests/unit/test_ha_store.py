"""Ajustes por entidad y registro de acciones de la casa (I3, #464): `services/ha/store.py`."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlmodel import Session, SQLModel, create_engine, select

from fogar_gateway.db import database
from fogar_gateway.db.models import (
    DEFAULT_HOME_ID,
    ClientRecord,
    HomeActionRecord,
    MembershipRecord,
    UserRecord,
)
from fogar_gateway.services.ha import store
from fogar_gateway.services.ha.policy import Everyday

HOME = DEFAULT_HOME_ID
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@pytest.fixture()
def engine(monkeypatch, tmp_path):
    """SQLite en fichero con el esquema de los modelos, como el `db_engine` de integración
    (claves foráneas activas por el listener de `database.py`)."""
    eng = create_engine(
        f"sqlite:///{tmp_path / 'gateway.db'}", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(eng)
    monkeypatch.setattr(database, "_engine", eng)
    yield eng
    eng.dispose()


def _device(engine, client_id: str, name: str, user_id: str | None = None) -> None:
    with Session(engine) as s:
        s.add(ClientRecord(id=client_id, name=name, key_hash=f"h-{client_id}", user_id=user_id))
        s.commit()


def _user(engine, user_id: str, name: str) -> None:
    with Session(engine) as s:
        s.add(UserRecord(id=user_id, username=user_id, display_name=name, password_hash="x"))
        s.flush()  # sin relación declarada, el ORM no ordena los dos INSERT
        s.add(MembershipRecord(user_id=user_id, home_id=HOME, role="member"))
        s.commit()


def _action_at(engine, at: datetime, entity_id: str = "light.sofa") -> None:
    with Session(engine) as s:
        s.add(HomeActionRecord(
            home_id=HOME, at=at, actor="machine", entity_id=entity_id, action="turn_on",
            outcome="ok",
        ))
        s.commit()


def test_override_roundtrip(engine):
    _device(engine, "tv", "Tele")
    assert store.overrides(HOME) == {}

    store.set_override(HOME, "lock.entrada", "all_delicate", "device", "tv")
    assert store.overrides(HOME) == {"lock.entrada": "all_delicate"}

    store.set_override(HOME, "lock.entrada", "blocked", "machine", None)
    assert store.overrides(HOME) == {"lock.entrada": "blocked"}
    assert store.overrides("otro-hogar") == {}

    assert store.delete_override(HOME, "lock.entrada") is True
    assert store.delete_override(HOME, "lock.entrada") is False
    assert store.overrides(HOME) == {}


def test_everyday_keeps_the_registry_id_and_loses_it_with_the_mode(engine):
    store.set_override(HOME, "switch.a", "everyday", "machine", None, registry_id="reg-1")
    assert store.overrides(HOME) == {"switch.a": Everyday("reg-1")}
    store.set_override(HOME, "switch.a", "blocked", "machine", None)
    assert store.overrides(HOME) == {"switch.a": "blocked"}
    store.set_override(HOME, "switch.a", "everyday", "machine", None)  # sin id no rebaja nada
    assert store.overrides(HOME) == {"switch.a": Everyday(None)}


def test_list_overrides_names_who_set_them(engine):
    _device(engine, "tv", "Tele")
    store.set_override(HOME, "lock.entrada", "blocked", "device", "tv")
    store.set_override(HOME, "cover.garaje", "all_delicate", "machine", None)

    rows = store.list_overrides(HOME)

    assert [r["entity_id"] for r in rows] == ["cover.garaje", "lock.entrada"]
    assert rows[0]["mode"] == "all_delicate"
    assert rows[0]["updated_by"] is None and rows[0]["updated_by_actor"] == "machine"
    assert rows[1]["mode"] == "blocked"
    assert rows[1]["updated_by"] == {"id": "tv", "name": "Tele"}
    assert rows[1]["updated_by_actor"] == "device"
    assert all(r["updated_at"].tzinfo is not None for r in rows)
    assert set(rows[0]) == {
        "entity_id", "mode", "updated_at", "updated_by", "updated_by_actor"
    }


def test_overrides_unknown_mode_counts_as_blocked(engine, caplog):
    """Falla cerrado: un modo que este código no conoce llega a la política como `blocked`,
    con un aviso que no lleva ni la entidad ni el valor; el listado enseña lo guardado."""
    store.set_override(HOME, "light.sofa", "all_delicate", "machine", None)
    with engine.begin() as c:
        c.execute(text(
            "INSERT INTO ha_entity_policies (home_id, entity_id, mode, updated_at, "
            "updated_by_actor) VALUES ('home', 'lock.entrada', 'raro', '2026-12-01', 'machine')"
        ))

    with caplog.at_level("WARNING", logger="fogar_gateway.services.ha.store"):
        result = store.overrides(HOME)

    assert result == {"light.sofa": "all_delicate", "lock.entrada": "blocked"}
    (record,) = caplog.records
    assert record.levelname == "WARNING" and "n=1" in record.getMessage()
    assert "lock.entrada" not in record.getMessage() and "raro" not in record.getMessage()
    assert [r["mode"] for r in store.list_overrides(HOME)] == ["all_delicate", "raro"]


def test_overrides_known_modes_do_not_warn(engine, caplog):
    store.set_override(HOME, "light.sofa", "blocked", "machine", None)
    with caplog.at_level("WARNING", logger="fogar_gateway.services.ha.store"):
        assert store.overrides(HOME) == {"light.sofa": "blocked"}
    assert caplog.records == []


def test_record_and_list_actions(engine):
    _user(engine, "u-ana", "Ana")
    _device(engine, "tv", "Tele")
    _device(engine, "phone", "Móvil", user_id="u-ana")

    store.record_action(HOME, "device", "tv", None, "light.sofa", "turn_on", "ok", None)
    store.record_action(
        HOME, "device", "phone", "u-ana", "lock.entrada", "unlock", "denied", "delicate_requires_admin"
    )
    store.record_action(HOME, "machine", None, None, "cover.garaje", "open", "confirmation_required", None)

    rows = store.list_actions(HOME, None, 50)

    assert [r["entity_id"] for r in rows] == ["cover.garaje", "lock.entrada", "light.sofa"]
    assert [r["id"] for r in rows] == sorted((r["id"] for r in rows), reverse=True)
    machine, phone, tv = rows
    assert machine["actor"] == "machine"
    assert machine["device"] is None and machine["user"] is None
    assert phone["actor"] == "device" and tv["actor"] == "device"
    assert machine["outcome"] == "confirmation_required"
    assert phone["device"] == {"id": "phone", "name": "Móvil"}
    assert phone["user"] == {"id": "u-ana", "name": "Ana"}
    assert phone["action"] == "unlock"
    assert phone["reason"] == "delicate_requires_admin"
    assert tv["device"] == {"id": "tv", "name": "Tele"} and tv["user"] is None
    assert tv["reason"] is None
    assert tv["at"].tzinfo is not None
    assert set(tv) == {
        "id", "at", "actor", "entity_id", "action", "outcome", "reason", "device", "user"
    }

    # `before` pagina; `limit` corta; otro hogar no ve nada.
    assert [r["id"] for r in store.list_actions(HOME, phone["id"], 50)] == [tv["id"]]
    assert [r["id"] for r in store.list_actions(HOME, None, 2)] == [machine["id"], phone["id"]]
    assert store.list_actions(HOME, tv["id"], 50) == []
    assert store.list_actions("otro-hogar", None, 50) == []


def test_prune_by_age_and_rows(engine, monkeypatch):
    monkeypatch.setattr(store, "ACTIONS_KEEP_ROWS", 3)
    _action_at(engine, NOW - timedelta(days=91), "light.vieja")
    for n in range(5):
        _action_at(engine, NOW - timedelta(days=5 - n), f"light.l{n}")

    assert store.prune(NOW) == 3  # la de 91 días y las dos más viejas de las cinco

    left = [r["entity_id"] for r in store.list_actions(HOME, None, 50)]
    assert left == ["light.l4", "light.l3", "light.l2"]
    assert store.prune(NOW) == 0


def test_prune_keeps_what_is_within_the_limits(engine):
    _action_at(engine, NOW - timedelta(days=store.ACTIONS_KEEP_DAYS - 1))
    _action_at(engine, NOW)
    assert store.prune(NOW) == 0
    assert len(store.list_actions(HOME, None, 50)) == 2
    assert (store.ACTIONS_KEEP_DAYS, store.ACTIONS_KEEP_ROWS) == (90, 10_000)


def test_retired_device_keeps_history(engine):
    """Retirar un aparato no borra su fila ni su nombre en el registro; la FK `SET NULL` solo
    actúa al borrar a la persona (que se lleva sus aparatos personales)."""
    _user(engine, "u-ana", "Ana")
    _device(engine, "phone", "Móvil", user_id="u-ana")
    _device(engine, "tv", "Tele")
    store.record_action(HOME, "device", "phone", "u-ana", "light.sofa", "turn_on", "ok", None)
    store.set_override(HOME, "lock.entrada", "blocked", "device", "phone")

    with Session(engine) as s:
        for record in s.exec(select(ClientRecord)).all():
            record.retired_at = NOW
            record.is_active = False
            s.add(record)
        s.commit()

    (row,) = store.list_actions(HOME, None, 50)
    assert row["device"] == {"id": "phone", "name": "Móvil"}
    assert row["user"] == {"id": "u-ana", "name": "Ana"}
    assert store.list_overrides(HOME)[0]["updated_by"] == {"id": "phone", "name": "Móvil"}

    with engine.begin() as c:  # foreign_keys=ON: el borrado arrastra sus aparatos personales
        c.execute(text("DELETE FROM users WHERE id = 'u-ana'"))

    (row,) = store.list_actions(HOME, None, 50)
    # Quien fue ya no existe, pero no fue la máquina: `actor` lo sigue diciendo.
    assert row["device"] is None and row["user"] is None and row["actor"] == "device"
    assert (row["entity_id"], row["action"], row["outcome"]) == ("light.sofa", "turn_on", "ok")
    (policy,) = store.list_overrides(HOME)
    assert policy["mode"] == "blocked" and policy["updated_by"] is None
    assert policy["updated_by_actor"] == "device"


def test_actor_is_required_and_checked(engine):
    """`actor` solo es `machine` o `device`: otro valor es un fallo de quien llama, no una fila."""
    with pytest.raises(ValueError):
        store.record_action(HOME, "robot", None, None, "light.sofa", "turn_on", "ok", None)
    with pytest.raises(ValueError):
        store.set_override(HOME, "light.sofa", "blocked", "robot", None)
    assert store.list_actions(HOME, None, 50) == [] and store.list_overrides(HOME) == []
