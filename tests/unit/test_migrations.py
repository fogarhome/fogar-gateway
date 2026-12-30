import logging

import pytest
from sqlalchemy import create_engine, inspect

import fogar_gateway.db.models  # noqa: F401
from fogar_gateway.core.config import settings
from fogar_gateway.db import database


def _point_at(monkeypatch, db_path) -> None:
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setattr(database, "CREATE_DB", True)
    database._engine = None


def test_fresh_db_upgrades_from_scratch(tmp_path, monkeypatch):
    db_path = tmp_path / "fresh.db"
    _point_at(monkeypatch, db_path)

    database.run_migrations()

    engine = create_engine(f"sqlite:///{db_path}")
    tables = inspect(engine).get_table_names()
    assert "clients" in tables
    assert "alembic_version" in tables
    columns = {c["name"] for c in inspect(engine).get_columns("clients")}
    assert {"id", "home_id", "user_id", "key_hash", "tool_calls_enabled"} <= columns
    assert {"homes", "users", "memberships", "conversations"} <= set(tables)


def test_audit_events_migration_upgrades_and_downgrades(tmp_path, monkeypatch):
    from alembic import command
    from alembic.script import ScriptDirectory

    db_path = tmp_path / "audit.db"
    _point_at(monkeypatch, db_path)
    # la cabeza vigente: test de tool_settings
    assert len(ScriptDirectory.from_config(database._alembic_config()).get_heads()) == 1
    database.run_migrations()
    engine = create_engine(f"sqlite:///{db_path}")
    columns = {c["name"] for c in inspect(engine).get_columns("audit_events")}
    assert {
        "id", "ts", "trace_id", "home_id", "actor_kind", "user_id", "role", "device_id", "channel",
        "agent_id", "run_id", "action", "level", "resource_type", "resource_id", "effect", "reason",
        "outcome", "duration_ms", "conversation_id", "provider_device_id", "target", "call_id",
        "detail",
    } == columns
    assert "ix_audit_events_ts" in {i["name"] for i in inspect(engine).get_indexes("audit_events")}

    command.downgrade(database._alembic_config(), "50a0e1f00008")
    assert "audit_events" not in inspect(create_engine(f"sqlite:///{db_path}")).get_table_names()
    assert {"home_actions", "tool_calls"} <= set(
        inspect(create_engine(f"sqlite:///{db_path}")).get_table_names()
    )  # las dos tablas viejas siguen
    database.run_migrations()  # y vuelve a subir
    assert "audit_events" in inspect(create_engine(f"sqlite:///{db_path}")).get_table_names()


def test_already_versioned_db_is_a_clean_noop(tmp_path, monkeypatch):
    db_path = tmp_path / "versioned.db"
    _point_at(monkeypatch, db_path)

    database.run_migrations()
    database._engine = None  # forzar reconexión, como en un segundo arranque real

    database.run_migrations()  # no debe lanzar excepción ni duplicar nada

    engine = create_engine(f"sqlite:///{db_path}")
    assert "clients" in inspect(engine).get_table_names()


def test_run_migrations_does_not_disable_existing_loggers(tmp_path, monkeypatch):
    """migrations/env.py calls fileConfig(alembic.ini) on every run_migrations()
    call — including at real gateway startup, not just in tests. alembic.ini's
    [loggers] section only declares root/sqlalchemy/alembic, so fileConfig's
    default disable_existing_loggers=True silently disables every already-
    created fogar_gateway.* logger (main.py imports all of them before lifespan() calls
    run_migrations()) for the rest of the process's life — no application log
    line, including the security/audit ones, ever reaches stdout again."""
    db_path = tmp_path / "logging_regression.db"
    _point_at(monkeypatch, db_path)

    probe_logger = logging.getLogger("fogar_gateway.some_module_that_already_exists")
    probe_logger.disabled = False

    database.run_migrations()

    assert probe_logger.disabled is False


def test_dispose_engine_disposes_and_resets_to_none(tmp_path, monkeypatch):
    db_path = tmp_path / "dispose.db"
    _point_at(monkeypatch, db_path)

    engine = database.get_engine()
    assert database._engine is engine

    database.dispose_engine()

    assert database._engine is None


def test_dispose_engine_is_a_noop_when_never_initialized(monkeypatch):
    monkeypatch.setattr(database, "_engine", None)
    database.dispose_engine()  # must not raise
    assert database._engine is None


def _insert_client(c, client_id: str, home: str = "home", user: str | None = None) -> None:
    from sqlalchemy import text

    c.execute(text(
        "INSERT INTO clients (id, home_id, user_id, name, key_hash, is_active, created_at, "
        "stt_language, stt_vad_thold, tts_voice, tts_speed, silence_timeout_s, push_enabled, "
        "tool_calls_enabled) VALUES (:id, :home, :user, 'X', :id, 1, '2026-11-21', 'es', 0, "
        "'v', 1, 2, 1, 0)"
    ), {"id": client_id, "home": home, "user": user})


def _insert_conversation(c, conv_id: str, client_id: str, home: str = "home",
                         owner: str | None = None) -> None:
    from sqlalchemy import text

    c.execute(text(
        "INSERT INTO conversations (id, home_id, client_id, owner_user_id, agent, session_key, "
        "kind, created_at, turn_count) VALUES (:id, :home, :client, :owner, 'main', :id, "
        "'created', '2026-11-21', 0)"
    ), {"id": conv_id, "home": home, "client": client_id, "owner": owner})


def test_4_0_schema_keeps_every_conversation_with_its_home_and_device(tmp_path, monkeypatch):
    """M20: el hogar existe desde la migración; una conversación no puede quedar en otro hogar
    que su dispositivo; un dispositivo con conversaciones no se borra (se retira); borrar a un
    usuario borra sus conversaciones privadas y sus dispositivos personales."""
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    _point_at(monkeypatch, tmp_path / "home.db")
    database.run_migrations()
    engine = database.get_engine()  # foreign_keys=ON, como en producción
    try:
        with engine.begin() as c:
            assert c.execute(text("SELECT id FROM homes")).scalars().all() == ["home"]
            c.execute(text("INSERT INTO homes (id, name, created_at) VALUES ('h2', 'Otro', "
                           "'2026-11-21')"))
            c.execute(text("INSERT INTO users (id, username, display_name, password_hash, "
                           "is_active, created_at) VALUES ('u1', 'sito', 'Sito', 'x', 1, "
                           "'2026-11-21')"))
            _insert_client(c, "tv")
            _insert_client(c, "mac", user="u1")
            _insert_conversation(c, "c-tv", "tv")
            _insert_conversation(c, "c-mac", "mac", owner="u1")
        with pytest.raises(IntegrityError), engine.begin() as c:  # otro hogar que su dispositivo
            _insert_conversation(c, "c-bad", "tv", home="h2")
        with pytest.raises(IntegrityError), engine.begin() as c:  # se retira, no se borra
            c.execute(text("DELETE FROM clients WHERE id = 'tv'"))
        with engine.begin() as c:
            c.execute(text("DELETE FROM users WHERE id = 'u1'"))
        with engine.connect() as c:
            assert c.execute(text("SELECT id FROM conversations")).scalars().all() == ["c-tv"]
            assert c.execute(text("SELECT id FROM clients")).scalars().all() == ["tv"]
    finally:
        database.dispose_engine()


def test_migration_drops_max_silence_turns(tmp_path, monkeypatch):
    """#394: una base 4.0.1 (con `max_silence_turns`) arranca la 5.0 sin perder clientes ni las
    conversaciones que cuelgan de ellos (la copia por lotes de `clients` no las borra en cascada)."""
    from alembic import command
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "old.db")
    command.upgrade(database._alembic_config(), "40a0e1f00001")
    engine = database.get_engine()
    try:
        with engine.begin() as c:
            assert "max_silence_turns" in {col["name"] for col in inspect(c).get_columns("clients")}
            c.execute(text(
                "INSERT INTO clients (id, home_id, name, key_hash, is_active, created_at, "
                "stt_language, stt_vad_thold, tts_voice, tts_speed, barge_in_enabled, "
                "barge_in_min_chars, silence_timeout_s, max_silence_turns, push_enabled, "
                "tool_calls_enabled) VALUES ('tv', 'home', 'TV', 'k', 1, '2026-11-21', 'es', 0, "
                "'v', 1, 1, 5, 7, 3, 1, 0)"
            ))
            _insert_conversation(c, "c-tv", "tv")
        database.run_migrations()
        with engine.connect() as c:
            assert "max_silence_turns" not in {col["name"] for col in inspect(c).get_columns("clients")}
            row = c.execute(text("SELECT id, silence_timeout_s FROM clients")).one()
            assert tuple(row) == ("tv", 7.0)
            assert c.execute(text("SELECT id FROM conversations")).scalars().all() == ["c-tv"]
            assert c.execute(text("PRAGMA foreign_key_check")).all() == []
    finally:
        database.dispose_engine()


def test_migration_drops_barge_in(tmp_path, monkeypatch):
    """#406: el barge-in sale del gateway. Una base con `barge_in_enabled`/`barge_in_min_chars`
    los pierde sin perder clientes ni sus conversaciones; bajar de versión los devuelve con sus
    valores por defecto de antes (True, 5)."""
    from alembic import command
    from sqlalchemy import text

    barge = {"barge_in_enabled", "barge_in_min_chars"}
    _point_at(monkeypatch, tmp_path / "barge.db")
    command.upgrade(database._alembic_config(), "50a0e1f00002")
    engine = database.get_engine()
    try:
        with engine.begin() as c:
            assert barge <= {col["name"] for col in inspect(c).get_columns("clients")}
            c.execute(text(
                "INSERT INTO clients (id, home_id, name, key_hash, is_active, created_at, "
                "stt_language, stt_vad_thold, tts_voice, tts_speed, barge_in_enabled, "
                "barge_in_min_chars, silence_timeout_s, push_enabled, "
                "tool_calls_enabled) VALUES ('tv', 'home', 'TV', 'k', 1, '2026-11-21', 'es', 0, "
                "'v', 1, 0, 9, 7, 1, 0)"
            ))
            _insert_conversation(c, "c-tv", "tv")
            # A person, their membership and a personal device with a private conversation.
            c.execute(text(
                "INSERT INTO users (id, username, display_name, password_hash, is_active, "
                "created_at) VALUES ('u-ana', 'ana', 'Ana', 'h', 1, '2026-11-21')"
            ))
            c.execute(text(
                "INSERT INTO memberships (user_id, home_id, role, agent) "
                "VALUES ('u-ana', 'home', 'owner', 'ana')"
            ))
            c.execute(text(
                "INSERT INTO clients (id, home_id, user_id, name, key_hash, is_active, created_at, "
                "stt_language, stt_vad_thold, tts_voice, tts_speed, barge_in_enabled, "
                "barge_in_min_chars, silence_timeout_s, push_enabled, "
                "tool_calls_enabled) VALUES ('phone', 'home', 'u-ana', 'Móvil', 'k2', 1, "
                "'2026-11-21', 'es', 0, 'v', 1, 1, 5, 2, 1, 0)"
            ))
            _insert_conversation(c, "c-phone", "phone", owner="u-ana")
        database.run_migrations()
        with engine.connect() as c:
            assert not barge & {col["name"] for col in inspect(c).get_columns("clients")}
            rows = c.execute(text("SELECT id, user_id, silence_timeout_s FROM clients ORDER BY id"))
            assert [tuple(r) for r in rows] == [("phone", "u-ana", 2.0), ("tv", None, 7.0)]
            assert c.execute(text("SELECT id, username FROM users")).all() == [("u-ana", "ana")]
            assert c.execute(text("SELECT user_id, home_id, role, agent FROM memberships")).all() == [
                ("u-ana", "home", "owner", "ana")
            ]
            convs = c.execute(text("SELECT id, owner_user_id FROM conversations ORDER BY id")).all()
            assert convs == [("c-phone", "u-ana"), ("c-tv", None)]
            assert c.execute(text("PRAGMA foreign_key_check")).all() == []
        engine.dispose()
        command.downgrade(database._alembic_config(), "50a0e1f00002")
        with engine.connect() as c:
            assert barge <= {col["name"] for col in inspect(c).get_columns("clients")}
            row = c.execute(text(
                "SELECT id, barge_in_enabled, barge_in_min_chars, silence_timeout_s FROM clients "
                "WHERE id = 'tv'"
            )).one()
            assert tuple(row) == ("tv", 1, 5, 7.0)
            assert c.execute(text("SELECT user_id FROM clients WHERE id = 'phone'")).scalar() == "u-ana"
            assert c.execute(text("SELECT COUNT(*) FROM memberships")).scalar() == 1
            assert c.execute(text("SELECT id FROM conversations ORDER BY id")).scalars().all() == [
                "c-phone", "c-tv"
            ]
            assert c.execute(text("PRAGMA foreign_key_check")).all() == []
    finally:
        database.dispose_engine()


def test_migration_adds_notify_device(tmp_path, monkeypatch):
    """#407 (Review Focus 5): una base de la PR 1/2b gana el dispositivo de avisos del hogar y de
    cada persona sin perder clientes, personas ni conversaciones; la columna queda NULL (no se
    rellena), su FK pone NULL al borrar el aparato y bajar de versión la quita."""
    from alembic import command
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "notify.db")
    command.upgrade(database._alembic_config(), "50a0e1f00003")
    engine = database.get_engine()
    try:
        with engine.begin() as c:
            assert "notify_client_id" not in {col["name"] for col in inspect(c).get_columns("homes")}
            c.execute(text(
                "INSERT INTO users (id, username, display_name, password_hash, is_active, "
                "created_at) VALUES ('u-ana', 'ana', 'Ana', 'h', 1, '2026-11-21')"
            ))
            c.execute(text(
                "INSERT INTO memberships (user_id, home_id, role, agent) "
                "VALUES ('u-ana', 'home', 'owner', 'ana')"
            ))
            _insert_client(c, "tv")
            _insert_client(c, "phone", user="u-ana")
            _insert_conversation(c, "c-tv", "tv")
            _insert_conversation(c, "c-phone", "phone", owner="u-ana")
        database.run_migrations()
        with engine.connect() as c:
            for table in ("homes", "memberships"):
                assert "notify_client_id" in {col["name"] for col in inspect(c).get_columns(table)}
            assert c.execute(text("SELECT id, notify_client_id FROM homes")).all() == [
                ("home", None)
            ]
            assert c.execute(text(
                "SELECT user_id, role, agent, notify_client_id FROM memberships"
            )).all() == [("u-ana", "owner", "ana", None)]
            rows = c.execute(text("SELECT id, user_id FROM clients ORDER BY id")).all()
            assert rows == [("phone", "u-ana"), ("tv", None)]
            convs = c.execute(text("SELECT id, owner_user_id FROM conversations ORDER BY id")).all()
            assert convs == [("c-phone", "u-ana"), ("c-tv", None)]
            assert c.execute(text("PRAGMA foreign_key_check")).all() == []
        # ON DELETE SET NULL (foreign_keys=ON, como en producción). Los aparatos se retiran, no se
        # borran; uno sin conversaciones sí se puede borrar y la elección no queda colgando.
        with engine.begin() as c:
            _insert_client(c, "spare")
            _insert_client(c, "spare-phone", user="u-ana")
            c.execute(text("UPDATE homes SET notify_client_id = 'spare'"))
            c.execute(text("UPDATE memberships SET notify_client_id = 'spare-phone'"))
        with engine.begin() as c:
            c.execute(text("DELETE FROM clients WHERE id IN ('spare', 'spare-phone')"))
        with engine.connect() as c:
            assert c.execute(text("SELECT notify_client_id FROM homes")).scalar() is None
            assert c.execute(text("SELECT notify_client_id FROM memberships")).scalar() is None
        engine.dispose()
        command.downgrade(database._alembic_config(), "50a0e1f00003")
        with engine.connect() as c:
            for table in ("homes", "memberships"):
                cols = {col["name"] for col in inspect(c).get_columns(table)}
                assert "notify_client_id" not in cols
            assert c.execute(text("SELECT COUNT(*) FROM memberships")).scalar() == 1
            assert c.execute(text("SELECT id FROM clients ORDER BY id")).scalars().all() == [
                "phone", "tv"
            ]
            assert c.execute(text("SELECT id FROM conversations ORDER BY id")).scalars().all() == [
                "c-phone", "c-tv"
            ]
            assert c.execute(text("PRAGMA foreign_key_check")).all() == []
    finally:
        database.dispose_engine()


def test_migration_gives_each_device_its_cap(tmp_path, monkeypatch):
    """#410: cada aparato existente recibe su tope: los del hogar y los de una persona miembro,
    `conversations:*`; los de un dueño o administrador, los cuatro. Bajar quita la columna."""
    import json

    from alembic import command
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "scopes.db")
    command.upgrade(database._alembic_config(), "50a0e1f00004")
    engine = database.get_engine()
    try:
        with engine.begin() as c:
            for uid, role in (("u-sito", "owner"), ("u-eva", "admin"), ("u-ana", "member")):
                c.execute(text(
                    "INSERT INTO users (id, username, display_name, password_hash, is_active, "
                    f"created_at) VALUES ('{uid}', '{uid}', '{uid}', 'h', 1, '2026-11-26')"
                ))
                c.execute(text(
                    "INSERT INTO memberships (user_id, home_id, role) "
                    f"VALUES ('{uid}', 'home', '{role}')"
                ))
            _insert_client(c, "tv")
            _insert_client(c, "mac", user="u-sito")
            _insert_client(c, "pc", user="u-eva")
            _insert_client(c, "phone", user="u-ana")
        database.run_migrations()
        with engine.connect() as c:
            rows = dict(c.execute(text("SELECT id, scopes FROM clients")).all())
        converse = ["conversations:read", "conversations:write"]
        everything = ["conversations:read", "conversations:write", "home:admin", "home:read"]
        assert {k: json.loads(v) for k, v in rows.items()} == {
            "tv": converse, "phone": converse, "mac": everything, "pc": everything,
        }
        engine.dispose()
        command.downgrade(database._alembic_config(), "50a0e1f00004")
        with engine.connect() as c:
            assert "scopes" not in {col["name"] for col in inspect(c).get_columns("clients")}
            assert c.execute(text("SELECT COUNT(*) FROM clients")).scalar() == 4
    finally:
        database.dispose_engine()


def test_a_3x_database_is_refused_untouched(tmp_path, monkeypatch):
    """La 4.0 no convierte una BD 3.x (M20): error claro y el fichero sin tocar."""
    from sqlalchemy import text

    db_path = tmp_path / "old.db"
    old = create_engine(f"sqlite:///{db_path}")
    with old.begin() as c:
        c.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        c.execute(text("INSERT INTO alembic_version VALUES ('5b1e7c2d9a40')"))
    old.dispose()
    before = db_path.read_bytes()
    _point_at(monkeypatch, db_path)
    try:
        with pytest.raises(database.DatabaseFromOldVersion, match=r"4\.0"):
            database.run_migrations()
    finally:
        database.dispose_engine()
    assert db_path.read_bytes() == before


def test_connections_keep_foreign_keys_on_after_migrating(tmp_path, monkeypatch):
    """env.py apaga foreign_keys en la conexión de la migración y la devuelve al pool del
    engine compartido: tiene que volver a ON, o un borrado de cliente en ella se saltaría el
    ON DELETE CASCADE (el listener de `connect` no corre al reusarla)."""
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "fk.db")
    database.run_migrations()
    engine = database.get_engine()
    conns = [engine.connect() for _ in range(3)]  # la del pool (la de la migración) y nuevas
    try:
        assert [c.execute(text("PRAGMA foreign_keys")).scalar() for c in conns] == [1, 1, 1]
    finally:
        for c in conns:
            c.close()
        database.dispose_engine()


def test_migration_adds_ha_control_tables(tmp_path, monkeypatch):
    """#464 (I3): `ha_entity_policies` y `home_actions` llegan sin tocar lo que había; sus FK a
    `clients` y `users` ponen NULL al borrar; bajar de versión quita las dos tablas."""
    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    new = {"ha_entity_policies", "home_actions"}
    _point_at(monkeypatch, tmp_path / "ha.db")
    command.upgrade(database._alembic_config(), "50a0e1f00005")
    engine = database.get_engine()
    try:
        with engine.begin() as c:
            assert not new & set(inspect(c).get_table_names())
            c.execute(text(
                "INSERT INTO users (id, username, display_name, password_hash, is_active, "
                "created_at) VALUES ('u-ana', 'ana', 'Ana', 'h', 1, '2026-12-01')"
            ))
            c.execute(text(
                "INSERT INTO memberships (user_id, home_id, role) VALUES ('u-ana', 'home', 'owner')"
            ))
            _insert_client(c, "tv")
            _insert_client(c, "phone", user="u-ana")
            _insert_conversation(c, "c-tv", "tv")
        database.run_migrations()
        with engine.connect() as c:
            assert new <= set(inspect(c).get_table_names())
            assert {col["name"] for col in inspect(c).get_columns("ha_entity_policies")} == {
                "home_id", "entity_id", "mode", "updated_at", "updated_by_actor",
                "updated_by_client_id", "registry_id",
            }
            assert {col["name"] for col in inspect(c).get_columns("home_actions")} == {
                "id", "home_id", "at", "actor", "client_id", "user_id", "entity_id", "action",
                "outcome", "reason",
            }
            assert inspect(c).get_pk_constraint("ha_entity_policies")["constrained_columns"] == [
                "home_id", "entity_id"
            ]
            assert [ix["column_names"] for ix in inspect(c).get_indexes("home_actions")] == [["at"]]
            assert c.execute(text("SELECT id FROM clients ORDER BY id")).scalars().all() == [
                "phone", "tv"
            ]
            assert c.execute(text("SELECT id FROM conversations")).scalars().all() == ["c-tv"]
        with engine.begin() as c:
            c.execute(text(
                "INSERT INTO ha_entity_policies (home_id, entity_id, mode, updated_at, "
                "updated_by_actor, updated_by_client_id) VALUES ('home', 'lock.entrada', "
                "'blocked', '2026-12-01', 'device', 'phone')"
            ))
            for _ in range(2):
                c.execute(text(
                    "INSERT INTO home_actions (home_id, at, actor, client_id, user_id, entity_id, "
                    "action, outcome) VALUES ('home', '2026-12-01', 'device', 'phone', 'u-ana', "
                    "'light.sofa', 'turn_on', 'ok')"
                ))
        with pytest.raises(IntegrityError), engine.begin() as c:  # un hogar que no existe
            c.execute(text(
                "INSERT INTO ha_entity_policies (home_id, entity_id, mode, updated_at, "
                "updated_by_actor) VALUES ('nope', 'light.x', 'blocked', '2026-12-01', 'machine')"
            ))
        with pytest.raises(IntegrityError), engine.begin() as c:  # sin decir quién fue
            c.execute(text(
                "INSERT INTO home_actions (home_id, at, entity_id, action, outcome) "
                "VALUES ('home', '2026-12-01', 'light.sofa', 'turn_on', 'ok')"
            ))
        with pytest.raises(IntegrityError), engine.begin() as c:
            c.execute(text(
                "INSERT INTO ha_entity_policies (home_id, entity_id, mode, updated_at) "
                "VALUES ('home', 'light.x', 'blocked', '2026-12-01')"
            ))
        with engine.begin() as c:  # foreign_keys=ON: borra también su aparato personal
            c.execute(text("DELETE FROM users WHERE id = 'u-ana'"))
        with engine.connect() as c:
            assert c.execute(text(
                "SELECT entity_id, mode, updated_by_actor, updated_by_client_id "
                "FROM ha_entity_policies"
            )).all() == [("lock.entrada", "blocked", "device", None)]
            assert c.execute(text(
                "SELECT id, actor, client_id, user_id, entity_id FROM home_actions ORDER BY id"
            )).all() == [
                (1, "device", None, None, "light.sofa"), (2, "device", None, None, "light.sofa")
            ]
            assert c.execute(text("PRAGMA foreign_key_check")).all() == []
        engine.dispose()
        command.downgrade(database._alembic_config(), "50a0e1f00005")
        with engine.connect() as c:
            assert not new & set(inspect(c).get_table_names())
            assert c.execute(text("SELECT id FROM clients")).scalars().all() == ["tv"]
            assert c.execute(text("SELECT id FROM conversations")).scalars().all() == ["c-tv"]
            assert c.execute(text("PRAGMA foreign_key_check")).all() == []
        engine.dispose()
        database.run_migrations()  # y vuelve a subir limpia
        with engine.connect() as c:
            assert new <= set(inspect(c).get_table_names())
    finally:
        database.dispose_engine()


def test_migration_adds_a_fixed_gateway_id(tmp_path, monkeypatch):
    """#472: subir crea `gateway_identity` con un solo UUID, que ya no cambia al volver a
    arrancar; no admite una segunda fila; bajar de versión quita la tabla."""
    import uuid

    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    from fogar_gateway.services.gateway_identity import load_gateway_id

    _point_at(monkeypatch, tmp_path / "gwid.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f00006")
    engine = database.get_engine()
    with engine.connect() as c:
        assert "gateway_identity" not in inspect(c).get_table_names()
    database.run_migrations()
    with engine.connect() as c:
        rows = c.execute(text("SELECT id, gateway_id FROM gateway_identity")).all()
    ((row_id, gateway_id),) = rows
    assert row_id == 1 and str(uuid.UUID(gateway_id)) == gateway_id
    database.run_migrations()  # un segundo arranque no lo cambia
    assert load_gateway_id(engine) == gateway_id
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(text(
            "INSERT INTO gateway_identity (id, gateway_id, created_at) "
            "VALUES (2, 'otro', '2026-12-03')"
        ))
    command.downgrade(cfg, "50a0e1f00006")
    with engine.connect() as c:
        assert "gateway_identity" not in inspect(c).get_table_names()


def test_load_gateway_id_creates_the_row_if_missing(tmp_path):
    """Una BD creada con `create_all` (los tests) no trae la fila: se crea al leerla."""
    from sqlmodel import SQLModel

    from fogar_gateway.services.gateway_identity import load_gateway_id

    engine = create_engine(f"sqlite:///{tmp_path / 'ca.db'}")
    SQLModel.metadata.create_all(engine)
    first = load_gateway_id(engine)
    assert load_gateway_id(engine) == first


def test_migration_agent_tools(tmp_path, monkeypatch):
    """#480: subir crea `tool_calls` y `device_profiles` con
    `ON DELETE SET NULL` en la persona; bajar las quita."""
    from alembic import command
    from alembic.script import ScriptDirectory
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "tools.db")
    cfg = database._alembic_config()
    assert len(ScriptDirectory.from_config(cfg).get_heads()) == 1  # la cabeza vigente: test de audit_events
    command.upgrade(cfg, "50a0e1f00007")
    engine = database.get_engine()
    new = {"tool_calls", "device_profiles"}
    with engine.connect() as c:
        assert not new & set(inspect(c).get_table_names())
    database.run_migrations()
    with engine.connect() as c:
        insp = inspect(c)
        assert new <= set(insp.get_table_names())
        assert [ix["column_names"] for ix in insp.get_indexes("tool_calls")] == [["at"]]
        fks = {fk["constrained_columns"][0]: fk for fk in insp.get_foreign_keys("device_profiles")}
        assert fks["user_id"]["options"].get("ondelete") == "SET NULL"
        assert fks["client_id"]["referred_table"] == "clients"
        assert insp.get_pk_constraint("device_profiles")["constrained_columns"] == [
            "client_id", "profile_id",
        ]
        assert c.execute(text("PRAGMA foreign_key_check")).all() == []
    command.downgrade(cfg, "50a0e1f00007")
    with engine.connect() as c:
        assert not new & set(inspect(c).get_table_names())


def test_migration_tool_settings(tmp_path, monkeypatch):
    """Herramientas desactivadas y familias del hogar: subir crea las dos tablas (vacías, en
    cascada con el aparato y el hogar), bajar las quita y vuelve a subir."""
    from alembic import command
    from alembic.script import ScriptDirectory
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "settings.db")
    cfg = database._alembic_config()
    assert len(ScriptDirectory.from_config(cfg).get_heads()) == 1  # the head now: test of vocabulary
    command.upgrade(cfg, "50a0e1f00009")
    engine = database.get_engine()
    new = {"device_disabled_tools", "tool_families"}
    with engine.connect() as c:
        assert not new & set(inspect(c).get_table_names())
    database.run_migrations()
    with engine.connect() as c:
        insp = inspect(c)
        assert new <= set(insp.get_table_names())
        assert insp.get_pk_constraint("device_disabled_tools")["constrained_columns"] == ["client_id", "tool"]
        assert insp.get_pk_constraint("tool_families")["constrained_columns"] == ["home_id", "family"]
        for table in new:
            for fk in insp.get_foreign_keys(table):
                # La familia de un aparato que desaparece queda vacante, no se borra.
                vacant = table == "tool_families" and fk["referred_table"] == "clients"
                assert fk["options"].get("ondelete") == ("SET NULL" if vacant else "CASCADE"), (table, fk)
        assert c.execute(text("SELECT count(*) FROM tool_families")).scalar() == 0
        assert c.execute(text("PRAGMA foreign_key_check")).all() == []
    command.downgrade(cfg, "50a0e1f00009")
    with engine.connect() as c:
        assert not new & set(inspect(c).get_table_names())
    database.run_migrations()
    with engine.connect() as c:
        assert new <= set(inspect(c).get_table_names())


def test_migration_vocabulary(tmp_path, monkeypatch):
    """G1: upgrade creates the two vocabulary tables (empty, CASCADE on the person and the home,
    one unique key per owner and case-folded text, the household's NULL owner included),
    downgrade drops them and they come back."""
    from alembic import command
    from alembic.script import ScriptDirectory
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    _point_at(monkeypatch, tmp_path / "vocabulary.db")
    cfg = database._alembic_config()
    assert ScriptDirectory.from_config(cfg).get_heads() == ["50a0e1f00022"]
    command.upgrade(cfg, "50a0e1f0000a")
    engine = database.get_engine()
    new = {"vocabulary_terms", "vocabulary_replacements"}
    with engine.connect() as c:
        assert not new & set(inspect(c).get_table_names())
    database.run_migrations()
    with engine.connect() as c:
        insp = inspect(c)
        assert new <= set(insp.get_table_names())
        for table in new:
            fks = {fk["constrained_columns"][0]: fk for fk in insp.get_foreign_keys(table)}
            assert fks["home_id"]["referred_table"] == "homes"
            assert fks["user_id"]["referred_table"] == "users"
            assert all(fk["options"].get("ondelete") == "CASCADE" for fk in fks.values())
        assert c.execute(text("PRAGMA foreign_key_check")).all() == []

    insert = (
        "INSERT INTO vocabulary_terms (home_id, user_id, term, term_key, source, hits, created_at) "
        "VALUES ('home', NULL, 'Main', 'main', 'manual', 0, CURRENT_TIMESTAMP)"
    )
    with engine.begin() as c:
        c.execute(text(insert))
    with pytest.raises(IntegrityError), engine.begin() as c:  # the household's NULL owner collides
        c.execute(text(insert))

    command.downgrade(cfg, "50a0e1f0000a")
    with engine.connect() as c:
        assert not new & set(inspect(c).get_table_names())
    database.run_migrations()
    with engine.connect() as c:
        assert new <= set(inspect(c).get_table_names())


def test_migration_adds_installation_id(tmp_path, monkeypatch):
    """Una base con datos gana `clients.installation_id` a NULL, única por persona y sin perder nada;
    al bajar se va, y un aparato de avisos que cerró sesión deja de estar elegido."""
    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    _point_at(monkeypatch, tmp_path / "installation.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f0000c")
    engine = database.get_engine()
    clients = "SELECT * FROM clients ORDER BY id"
    try:
        with engine.begin() as c:
            for uid in ("ana", "bea"):
                c.execute(text(
                    "INSERT INTO users (id, username, display_name, password_hash, is_active, "
                    f"created_at) VALUES ('{uid}', '{uid}', '{uid}', 'h', 1, '2026-12-23')"
                ))
                c.execute(text(
                    f"INSERT INTO memberships (user_id, home_id, role) VALUES ('{uid}', 'home', 'member')"
                ))
            _insert_client(c, "tv")
            for cid, uid in (("mac", "ana"), ("mac2", "ana"), ("bea-mac", "bea")):
                _insert_client(c, cid, user=uid)
            _insert_conversation(c, "c-mac", "mac", owner="ana")
            before = [dict(r) for r in c.execute(text(clients)).mappings()]
        database.run_migrations()
        with engine.connect() as c:
            after = [dict(r) for r in c.execute(text(clients)).mappings()]
            assert after == [{**r, "installation_id": None} for r in before]  # varios NULL de Ana conviven
        with engine.begin() as c:  # el mismo id en dos personas sí
            c.execute(text("UPDATE clients SET installation_id = 'x' WHERE id IN ('mac', 'bea-mac')"))
            c.execute(text("UPDATE clients SET retired_at = '2026-12-23' WHERE id = 'mac'"))
            c.execute(text("UPDATE memberships SET notify_client_id = 'mac' WHERE user_id = 'ana'"))
            c.execute(text("UPDATE memberships SET notify_client_id = 'bea-mac' WHERE user_id = 'bea'"))
        with pytest.raises(IntegrityError), engine.begin() as c:  # dos de la misma persona no
            c.execute(text("UPDATE clients SET installation_id = 'x' WHERE id = 'mac2'"))
        engine.dispose()
        command.downgrade(cfg, "50a0e1f0000c")
        with engine.connect() as c:
            assert "installation_id" not in {col["name"] for col in inspect(c).get_columns("clients")}
            assert c.execute(text("SELECT COUNT(*) FROM clients")).scalar() == 4
            assert c.execute(text("SELECT id FROM conversations")).scalars().all() == ["c-mac"]
            assert c.execute(text(
                "SELECT user_id, notify_client_id FROM memberships ORDER BY user_id"
            )).all() == [("ana", None), ("bea", "bea-mac")]
            assert c.execute(text("PRAGMA foreign_key_check")).all() == []
        database.run_migrations()  # y vuelve a subir
    finally:
        database.dispose_engine()


def test_migration_adds_person_agents(tmp_path, monkeypatch):
    """Una base con gente gana `memberships.allowed_agents` a NULL (todos): nadie pierde nada."""
    from alembic import command
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "agents.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f0000d")
    engine = database.get_engine()
    rows = "SELECT * FROM memberships ORDER BY user_id"
    try:
        with engine.begin() as c:
            for uid, role, agent in (("ana", "member", "main"), ("sito", "owner", None)):
                c.execute(text(
                    "INSERT INTO users (id, username, display_name, password_hash, is_active, "
                    f"created_at) VALUES ('{uid}', '{uid}', '{uid}', 'h', 1, '2026-12-23')"
                ))
                c.execute(text(
                    "INSERT INTO memberships (user_id, home_id, role, agent) VALUES (:u, 'home', :r, :a)"
                ), {"u": uid, "r": role, "a": agent})
            _insert_client(c, "mac", user="ana")
            c.execute(text("UPDATE memberships SET notify_client_id = 'mac' WHERE user_id = 'ana'"))
            before = [dict(r) for r in c.execute(text(rows)).mappings()]
        database.run_migrations()
        with engine.connect() as c:
            after = [dict(r) for r in c.execute(text(rows)).mappings()]
            assert after == [{**r, "allowed_agents": None, "role_id": None} for r in before]
        engine.dispose()
        command.downgrade(cfg, "50a0e1f0000d")
        with engine.connect() as c:
            assert [dict(r) for r in c.execute(text(rows)).mappings()] == before
            assert c.execute(text("PRAGMA foreign_key_check")).all() == []
        database.run_migrations()  # y vuelve a subir
    finally:
        database.dispose_engine()


def test_migration_adds_roles(tmp_path, monkeypatch):
    """Nadie cambia al actualizar; un rol con gente no se borra; al volver atrás, su gente es miembro."""
    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    _point_at(monkeypatch, tmp_path / "roles.db")
    cfg = database._alembic_config()
    database.run_migrations()
    engine = database.get_engine()
    with engine.begin() as c:
        c.execute(text("INSERT INTO users (id, username, display_name, password_hash, is_active, created_at)"
                       " VALUES ('u', 'u', 'U', 'x', 1, '2026-12-25')"))
        c.execute(text("INSERT INTO roles (id, home_id, name, permissions, created_at)"
                       " VALUES ('r', 'home', 'R', '[]', '2026-12-25')"))
        c.execute(text("INSERT INTO memberships (user_id, home_id, role, role_id) VALUES ('u', 'home', 'member', 'r')"))
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(text("DELETE FROM roles WHERE id = 'r'"))
    engine.dispose()
    command.downgrade(cfg, "50a0e1f0000e")
    with engine.connect() as c:
        assert c.execute(text("SELECT role FROM memberships WHERE user_id = 'u'")).scalar() == "member"
        assert "roles" not in inspect(c).get_table_names()
        assert c.execute(text("PRAGMA foreign_key_check")).all() == []


def test_migration_adds_automations(tmp_path, monkeypatch):
    """Una base con datos gana `automations` y `notices` vacías; al bajar se van y no se pierde nada
    de lo demás. Con la persona se borra lo suyo; con la conversación o el aparato, solo el enlace."""
    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    _point_at(monkeypatch, tmp_path / "automations.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f00010")
    engine = database.get_engine()
    new = {"automations", "notices"}
    insert = (
        "INSERT INTO automations (id, home_id, owner_user_id, client_id, conversation_id, kind, text, "
        "next_at, days, status, request_key, created_at) VALUES (:id, 'home', :owner, 'tv', 'c-tv', "
        "'timer', '', '2026-12-25 10:00:00', '', 'active', :id, '2026-12-25 09:00:00')"
    )
    try:
        with engine.begin() as c:
            assert not new & set(inspect(c).get_table_names())
            c.execute(text(
                "INSERT INTO users (id, username, display_name, password_hash, is_active, created_at) "
                "VALUES ('ana', 'ana', 'ana', 'h', 1, '2026-12-23')"
            ))
            _insert_client(c, "tv")
            _insert_conversation(c, "c-tv", "tv")
        database.run_migrations()
        with engine.begin() as c:
            assert new <= set(inspect(c).get_table_names())
            for owner, id_ in ((None, "comun"), ("ana", "suya")):
                c.execute(text(insert), {"id": id_, "owner": owner})
        with pytest.raises(IntegrityError), engine.begin() as c:  # un reintento no la duplica
            c.execute(text(insert.replace("VALUES (:id", "VALUES ('otra'")), {"id": "suya", "owner": "ana"})
        with engine.begin() as c:
            c.execute(text("DELETE FROM users WHERE id = 'ana'"))
            c.execute(text("DELETE FROM conversations WHERE id = 'c-tv'"))
            assert c.execute(text("SELECT id, client_id, conversation_id FROM automations")).all() == [
                ("comun", "tv", None)]
        engine.dispose()
        command.downgrade(cfg, "50a0e1f00010")
        with engine.connect() as c:
            assert not new & set(inspect(c).get_table_names())
            assert c.execute(text("SELECT id FROM clients")).scalars().all() == ["tv"]
            assert c.execute(text("PRAGMA foreign_key_check")).all() == []
        database.run_migrations()  # y vuelve a subir
        with engine.connect() as c:
            assert c.execute(text("SELECT COUNT(*) FROM automations")).scalar() == 0
    finally:
        database.dispose_engine()


def test_migration_orders_keeps_the_reminders_and_notices_there_are(tmp_path, monkeypatch):
    """Subir y bajar rehace `automations` y `notices`: lo que ya había sigue igual y enlazado; bajar solo
    quita los encargos."""
    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    _point_at(monkeypatch, tmp_path / "orders.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f00013")
    engine = database.get_engine()

    def automation(c, id, kind, status="active"):
        c.execute(text(
            "INSERT INTO automations (id, home_id, kind, text, days, next_at, status, request_key, created_at)"
            f" VALUES ('{id}', 'home', '{kind}', 'x', 'mon', '2026-12-26', '{status}', '{id}', '2026-12-26')"
        ))

    def notice(c, id, automation_id, kind):
        c.execute(text(
            "INSERT INTO notices (id, home_id, automation_id, kind, text, due_at, created_at"
            f"{', sticky' if kind == 'order' else ''}) VALUES ('{id}', 'home', '{automation_id}', '{kind}',"
            f" 'x', '2026-12-26', '2026-12-26'{', 0' if kind == 'order' else ''})"
        ))

    with engine.begin() as c:
        automation(c, "a1", "reminder")
        notice(c, "n1", "a1", "reminder")
    old_a, old_n = "id, kind, text, days, next_at, status, request_key", "id, automation_id, kind, text, due_at"

    def kept():
        with engine.connect() as c:
            assert c.execute(text("PRAGMA foreign_key_check")).all() == []
            return (
                c.execute(text(f"SELECT {old_a} FROM automations")).all(),
                c.execute(text(f"SELECT {old_n} FROM notices")).all(),
            )

    before = kept()
    database.run_migrations()
    assert kept() == before
    with engine.connect() as c:
        assert c.execute(text("SELECT sticky, outcome FROM notices")).all() == [(0, None)]
        indexes = {i["name"] for i in inspect(c).get_indexes("automations")}
        assert "ix_automations_status_next_at" in indexes
    with engine.begin() as c:
        automation(c, "o1", "order", "paused")
        notice(c, "n2", "o1", "order")
    with pytest.raises(IntegrityError), engine.begin() as c:
        automation(c, "z", "otra")
    command.downgrade(cfg, "50a0e1f00013")
    assert kept() == before
    with engine.connect() as c:
        assert "automation_runs" not in inspect(c).get_table_names()
    with pytest.raises(IntegrityError), engine.begin() as c:
        automation(c, "o2", "order")
    database.run_migrations()
    assert kept() == before


def test_migration_everyday_registry_id(tmp_path, monkeypatch):
    """`registry_id` nace NULL y lo que ya había se conserva. Bajar quita las «Cotidiana»: la versión
    de antes no conoce el modo (lo daría por bloqueado) y para ella esas entidades ya son cotidianas."""
    from alembic import command
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "everyday.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f00014")
    engine = database.get_engine()
    insert = "INSERT INTO ha_entity_policies (home_id, entity_id, mode, updated_at, updated_by_actor) VALUES ('home', '{}', '{}', '2026-12-27', 'machine')"
    with engine.begin() as c:
        c.execute(text(insert.format("light.a", "blocked")))
    database.run_migrations()
    with engine.begin() as c:
        c.execute(text(insert.format("switch.a", "everyday")))
        assert c.execute(text("SELECT entity_id, registry_id FROM ha_entity_policies ORDER BY 1")).all() == [
            ("light.a", None), ("switch.a", None)]
    command.downgrade(cfg, "50a0e1f00014")
    with engine.connect() as c:
        assert c.execute(text("SELECT entity_id, mode FROM ha_entity_policies")).all() == [("light.a", "blocked")]
        assert "registry_id" not in {x["name"] for x in inspect(c).get_columns("ha_entity_policies")}
    database.run_migrations()


def test_migration_shared_agents_keeps_the_ones_there_are(tmp_path, monkeypatch):
    """Los de antes siguen siendo de quien eran y con la lista de siempre. Al bajar, uno común queda sin
    dueño: la versión de antes no se lo da a nadie."""
    from alembic import command
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "agents.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f00015")
    engine = database.get_engine()
    insert = "INSERT INTO personal_agents (agent_id, state, created_at) VALUES ('{}', 'ready', '2026-12-28')"
    with engine.begin() as c:
        c.execute(text(insert.format("viejo")))
    database.run_migrations()
    with engine.begin() as c:
        c.execute(text("INSERT INTO personal_agents (agent_id, state, created_at, shared, name, tools)"
                       " VALUES ('comun', 'ready', '2026-12-28', 1, 'Común', 'web')"))
        assert c.execute(text("SELECT agent_id, shared, name, tools FROM personal_agents ORDER BY 1 DESC")).all() == [
            ("viejo", 0, None, None), ("comun", 1, "Común", "web")]
    command.downgrade(cfg, "50a0e1f00015")
    with engine.connect() as c:
        assert c.execute(text("SELECT agent_id, user_id FROM personal_agents ORDER BY 1")).all() == [
            ("comun", None), ("viejo", None)]
    database.run_migrations()


def test_migration_house_rules_goes_up_and_down(tmp_path, monkeypatch):
    """La tabla nace vacía, admite un solo sujeto por regla y ninguna repetida; bajar la quita entera."""
    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    _point_at(monkeypatch, tmp_path / "rules.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f00016")
    engine = database.get_engine()
    database.run_migrations()

    def add(id, columns, values):
        with engine.begin() as c:
            c.execute(text(
                f"INSERT INTO ha_rules (id, home_id, target, effect, created_at, {columns})"
                f" VALUES ('{id}', 'home', 'all', 'deny', '2026-12-28', {values})"
            ))

    add("r1", "builtin", "'member'")
    for id, columns, values in (
        ("r2", "builtin", "'member'"), ("r3", "builtin", "'owner'"), ("r4", "builtin", "NULL"),
        ("r5", "builtin, user_id", "'admin', 'u1'"),
    ):
        with pytest.raises(IntegrityError):
            add(id, columns, values)
    add("r6", "builtin", "'admin'")
    command.downgrade(cfg, "50a0e1f00016")
    with engine.connect() as c:
        assert "ha_rules" not in inspect(c).get_table_names()
    database.run_migrations()
    with engine.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM ha_rules")).scalar() == 0


def test_migration_archived_conversations_goes_up_and_down(tmp_path, monkeypatch):
    """Al subir, ninguna archivada; bajar quita la columna y conserva las conversaciones."""
    from alembic import command
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "archived.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f00017")
    engine = database.get_engine()
    with engine.begin() as c:
        c.execute(text("INSERT INTO clients (id, home_id, name, key_hash, is_active, created_at, stt_language,"
                       " stt_vad_thold, tts_voice, tts_speed, silence_timeout_s, push_enabled, tool_calls_enabled)"
                       " VALUES ('c', 'home', 'X', 'h', 1, '2026-12-28', 'es', 0, 'v', 1, 2, 1, 0)"))
        c.execute(text("INSERT INTO conversations (id, home_id, client_id, agent, session_key, kind, created_at,"
                       " turn_count) VALUES ('a', 'home', 'c', 'main', 'k', 'created', '2026-12-28', 3)"))
    command.upgrade(cfg, "50a0e1f00018")
    with engine.begin() as c:
        assert c.execute(text("SELECT id, archived_at FROM conversations")).all() == [("a", None)]
        c.execute(text("UPDATE conversations SET archived_at = '2026-12-28'"))
    command.downgrade(cfg, "50a0e1f00017")
    with engine.connect() as c:
        assert "archived_at" not in {x["name"] for x in inspect(c).get_columns("conversations")}
        assert c.execute(text("SELECT id, turn_count FROM conversations")).all() == [("a", 3)]
        assert "uq_conversations_default_day" in {i["name"] for i in inspect(c).get_indexes("conversations")}
    database.run_migrations()


def test_migration_deleting_conversations_goes_up_and_down(tmp_path, monkeypatch):
    """Al subir, ninguna eliminándose; bajar quita la columna y conserva las conversaciones."""
    from alembic import command
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "deleting.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f00020")
    engine = database.get_engine()
    with engine.begin() as c:
        c.execute(text("INSERT INTO clients (id, home_id, name, key_hash, is_active, created_at, stt_language,"
                       " stt_vad_thold, tts_voice, tts_speed, silence_timeout_s, push_enabled, tool_calls_enabled)"
                       " VALUES ('c', 'home', 'X', 'h', 1, '2026-12-28', 'es', 0, 'v', 1, 2, 1, 0)"))
        c.execute(text("INSERT INTO conversations (id, home_id, client_id, agent, session_key, kind, created_at,"
                       " turn_count, archived_at) VALUES ('a', 'home', 'c', 'main', 'k', 'created', '2026-12-28',"
                       " 3, '2026-12-28')"))
    command.upgrade(cfg, "50a0e1f00021")
    with engine.begin() as c:
        assert c.execute(text("SELECT id, deleting_at FROM conversations")).all() == [("a", None)]
        c.execute(text("UPDATE conversations SET deleting_at = '2026-12-28'"))
    command.downgrade(cfg, "50a0e1f00020")
    with engine.connect() as c:
        assert "deleting_at" not in {x["name"] for x in inspect(c).get_columns("conversations")}
        assert c.execute(text("SELECT id, turn_count, archived_at IS NULL FROM conversations")).all() == [("a", 3, 0)]
    database.run_migrations()


def test_migration_marks_the_passwords_someone_else_set(tmp_path, monkeypatch):
    """Quien ya usó su cuenta la cambia desde una sesión suya (`from_device`): quien la puso no puede
    adelantarse; sin aparatos aún no hay nada suyo (`at_login`). También quien la cambió con `PUT
    /auth/me/password` (#649): quien conocía la de antes pudo «cambiarla» por la misma como ella, y la
    auditoría no lo distingue. Los aparatos y sus llaves no cambian: las sesiones abiertas siguen."""
    from alembic import command
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "password.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f00018")
    engine = database.get_engine()
    devices = "SELECT * FROM clients ORDER BY id"
    try:
        with engine.begin() as c:
            for uid in ("ana", "nuria", "sito", "eva", "luis"):
                c.execute(text(
                    "INSERT INTO users (id, username, display_name, password_hash, is_active, "
                    f"created_at) VALUES ('{uid}', '{uid}', '{uid}', 'h', 1, '2026-12-23')"
                ))
            _insert_client(c, "mac-ana", user="ana")
            _insert_client(c, "viejo-sito", user="sito")
            c.execute(text("UPDATE clients SET retired_at = '2026-12-24' WHERE id = 'viejo-sito'"))
            _insert_client(c, "salon")
            _insert_client(c, "mac-eva", user="eva")
            _insert_client(c, "mac-luis", user="luis")

            def audit(ts, who, action, resource, effect="allow"):
                c.execute(text(
                    "INSERT INTO audit_events (ts, trace_id, actor_kind, user_id, role, channel, action, level, "
                    f"resource_type, resource_id, effect) VALUES ('{ts}', 't', 'person', '{who}', 'member', "
                    f"'http', '{action}', 'operate', 'user', '{resource}', '{effect}')"
                ))

            audit("2026-12-27 10:00:00", "eva", "self.password.set", "eva")  # ¿ella, o quien la sabía?
            audit("2026-12-27 11:00:00", "ana", "self.password.set", "ana", effect="deny")  # falló
            audit("2026-12-25 10:00:00", "luis", "self.password.set", "luis")
            audit("2026-12-26 10:00:00", None, "home.users.password.set", "luis")  # y luego otro la puso
            before = [dict(r) for r in c.execute(text(devices)).mappings()]
        database.run_migrations()
        with engine.connect() as c:
            states = dict(c.execute(text("SELECT id, must_change_password FROM users")).all())
            assert states == {"ana": "from_device", "sito": "from_device", "nuria": "at_login",
                              "eva": "from_device", "luis": "from_device"}
            assert [dict(r) for r in c.execute(text(devices)).mappings()] == before
        engine.dispose()
        command.downgrade(cfg, "50a0e1f00018")
        with engine.connect() as c:
            assert "must_change_password" not in {r[1] for r in c.execute(text("PRAGMA table_info(users)"))}
            assert c.execute(text("SELECT count(*) FROM users")).scalar() == 5
        database.run_migrations()  # y vuelve a subir
    finally:
        database.dispose_engine()


def test_migration_keeps_the_login_brake_of_each_account(tmp_path, monkeypatch):
    """Cada cuenta empieza sin fallos; bajar quita las columnas y deja a la gente como estaba."""
    from alembic import command
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "brake.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f00019")
    engine = database.get_engine()
    try:
        with engine.begin() as c:
            c.execute(text(
                "INSERT INTO users (id, username, display_name, password_hash, is_active, created_at) "
                "VALUES ('ana', 'ana', 'Ana', 'h', 1, '2026-12-23')"
            ))
        database.run_migrations()
        with engine.connect() as c:
            assert c.execute(text("SELECT failed_logins, login_blocked_until FROM users")).all() == [(0, None)]
        engine.dispose()
        command.downgrade(cfg, "50a0e1f00019")
        with engine.connect() as c:
            columns = {r[1] for r in c.execute(text("PRAGMA table_info(users)"))}
            assert not {"failed_logins", "login_blocked_until"} & columns
            assert c.execute(text("SELECT count(*) FROM users")).scalar() == 1
        database.run_migrations()
    finally:
        database.dispose_engine()


def test_migration_leaving_goes_up_and_down(tmp_path, monkeypatch):
    """Al subir, nadie está de baja; al bajar, quien lo estaba queda desactivado, no borrado."""
    from alembic import command
    from sqlalchemy import text

    _point_at(monkeypatch, tmp_path / "leaving.db")
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f00022")
    engine = database.get_engine()
    with engine.begin() as c:
        c.execute(text("INSERT INTO users (id, username, display_name, password_hash, is_active, created_at, purge_at, failed_logins)"
                       " VALUES ('u', 'joan', 'Joan', 'h', 0, '2026-12-30', '2027-01-29', 0)"))
    command.downgrade(cfg, "50a0e1f00021")
    with engine.connect() as c:
        for table in ("users", "personal_agents"):
            assert "purge_at" not in {x["name"] for x in inspect(c).get_columns(table)}
        assert c.execute(text("SELECT id, is_active FROM users")).all() == [("u", 0)]
    database.run_migrations()
    with engine.connect() as c:
        assert c.execute(text("SELECT purge_at FROM users")).all() == [(None,)]
