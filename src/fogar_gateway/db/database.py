import sqlite3
from collections.abc import Generator
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import event, text
from sqlalchemy.engine import Engine, make_url
from sqlmodel import Session, create_engine

from fogar_gateway import access, paths
from fogar_gateway.core.config import settings

_engine = None
_ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"

# Decisión 5 de M14c: el gateway no crea nunca una BD en silencio. Lo activan `fogar-gw init`
# y `fogar-gw serve --create-db` (la imagen Docker).
CREATE_DB = False


# Lo que espera una conexión a que otra suelte la BD antes de dar `database is locked` (el de
# sqlite3 son 5 s): al arrancar reconectan todos los aparatos a la vez (green-house, 2026-12-21).
BUSY_TIMEOUT_S = 30


@event.listens_for(Engine, "connect")
def _sqlite_pragmas(dbapi_connection, _record) -> None:
    """En cada conexión SQLite:

    - `busy_timeout` primero, para que el cambio a WAL también espere.
    - WAL (se guarda en el fichero): una lectura nunca espera a una escritura ni la bloquea; solo
      dos escrituras se turnan. `synchronous` se queda en FULL (el de SQLite): con NORMAL, un
      apagón podría perder claves recién entregadas por `/pair` o `rotate-key`.
    - Claves foráneas (M19): SQLite no las aplica por defecto, y `conversations.client_id` borra
      en cascada con su cliente y rechaza un cliente que no existe. Las migraciones las
      desactivan en su conexión (migrations/env.py).
    """
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_S * 1000}")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


class DatabaseMissing(RuntimeError):
    """No hay BD en la ruta configurada y no se ha pedido crearla."""


class DatabaseFromOldVersion(DatabaseMissing):
    """La BD es de una versión anterior a la 4.0: no se convierte (M20, instalación nueva)."""


def _ensure_sqlite_dir(database_url: str) -> None:
    """Crea el directorio padre del fichero SQLite si no existe (issue #124).

    Idempotente. Docker lo enmascaraba con el bind mount de `./data`; en un
    checkout limpio, `sqlite:///data/gateway.db` fallaba con OperationalError.
    No-op para bases en memoria y para URLs que no son SQLite.
    """
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        return
    Path(url.database).parent.mkdir(parents=True, exist_ok=True)


def _init_hint() -> str:
    # En Docker no hay `fogar-gw init`: la imagen crea la BD con `serve --create-db`.
    if access.in_docker():
        return ("la imagen la crea al arrancar con `serve --create-db`: revisa que el volumen de "
                "datos de docker-compose esté montado")
    return "créala con `fogar-gw init`"


def _require_db() -> None:
    db = paths.sqlite_file(settings.DATABASE_URL)
    if db is not None and not db.exists() and not CREATE_DB:
        raise DatabaseMissing(
            f"No existe la base de datos {db}. Si es una instalación nueva, {_init_hint()}. "
            "Si ya tenías una, copia aquí su gateway.db (o usa "
            "FOGAR_GATEWAY_HOME/--home para apuntar a su directorio base)."
        )


def require_database() -> None:
    """Para el arranque, antes del candado: sin BD, se para sin crear nada (ni data/).

    Con un engine ya abierto (o inyectado en tests) la BD ya está elegida.
    """
    if _engine is None:
        _require_db()


def get_engine():
    global _engine
    if _engine is None:
        # Aquí y no solo en run_migrations: conectar crearía el fichero vacío, también desde
        # la CLI `alembic` (env.py usa este engine).
        _require_db()
        _ensure_sqlite_dir(settings.DATABASE_URL)
        _engine = create_engine(
            settings.DATABASE_URL,
            connect_args={"check_same_thread": False},
            # A failed statement's message must not carry its parameters: some are personal
            # data (the vocabulary texts) and SQLAlchemy errors reach logs and tracebacks.
            hide_parameters=True,
        )
    return _engine


def dispose_engine() -> None:
    """Disposes the current engine's connection pool and resets the module-
    level singleton so a subsequent get_engine() call builds a fresh one.
    Called by the app lifespan on shutdown (issue #110) — without this, the
    SQLite file handle can outlive the process's graceful-shutdown window,
    which is how "database is locked" errors on restart happen."""
    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None


def _alembic_config() -> Config:
    cfg = Config(str(_ALEMBIC_INI))
    # Desde la app no se aplica la config de logging de alembic.ini (#249).
    cfg.attributes["configure_logger"] = False
    return cfg


def run_migrations() -> None:
    """
    `alembic upgrade head` sobre settings.DATABASE_URL: crea el esquema en una BD nueva y
    aplica solo las pendientes en una ya versionada. Una BD con `clients` pero sin
    `alembic_version` (anterior a Alembic) ya no se sella: falla al crear la tabla (#265).
    """
    _require_db()  # antes de Alembic: el error sale tal cual, sin envolver
    cfg = _alembic_config()
    _refuse_old_schema(cfg)
    command.upgrade(cfg, "head")


def _refuse_old_schema(cfg: Config) -> None:
    """Una BD con una revisión que no es de esta cadena (la 3.x) no se toca: M20 empezó un
    esquema nuevo sin migración de datos."""
    from alembic.script import ScriptDirectory
    from sqlalchemy import inspect

    with get_engine().connect() as conn:
        if "alembic_version" not in inspect(conn).get_table_names():
            return
        current = conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    known = {rev.revision for rev in ScriptDirectory.from_config(cfg).walk_revisions()}
    if any(rev not in known for rev in current):
        raise DatabaseFromOldVersion(
            "La base de datos es de una versión anterior a la 4.0 y no se convierte. "
            + ("Mueve este gateway.db a otro sitio y reinicia el contenedor para crear una nueva."
               if access.in_docker() else
               "Instala de cero en otro directorio base (`fogar-gw --home DIR init`) o mueve "
               "este gateway.db a otro sitio y ejecuta `fogar-gw init`.")
        )


def write_lock(session: Session) -> None:
    """Toma ya la escritura de SQLite: lo que se lea después no cambia hasta el `commit`. Mientras
    tanto nadie más escribe, tampoco la auditoría por otra conexión (`audit_sync`, `check`)."""
    session.execute(text("BEGIN IMMEDIATE"))


def get_db_session() -> Generator[Session, None, None]:
    with Session(get_engine()) as session:
        yield session
