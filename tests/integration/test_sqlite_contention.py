"""Una ráfaga de reconexiones al arrancar no da 500 por `database is locked` (green-house,
2026-12-21: ocho fallos en la búsqueda por `key_hash` mientras otra conexión escribía)."""

import sqlite3
import threading
import time

from sqlalchemy import text

from fogar_gateway.db import database
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.db_client import db_client
from tests.integration.conftest import CLIENT_ID, VALID_KEY


def _holder(db_engine) -> sqlite3.Connection:
    path = db_engine.url.database
    return sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=0)


def test_reads_do_not_wait_for_a_writer(db_engine, seed_client):
    """Con WAL, la búsqueda del aparato no espera a una escritura en curso (sin WAL, `BEGIN
    EXCLUSIVE` la bloquea hasta el timeout y acaba en `database is locked`)."""
    holder = _holder(db_engine)
    holder.execute("BEGIN EXCLUSIVE")
    holder.execute("UPDATE clients SET name = 'otro' WHERE id = ?", (CLIENT_ID,))
    try:
        start = time.monotonic()
        client, _ = db_client._lookup(hash_key(VALID_KEY))
        assert time.monotonic() - start < 1.0
        assert client.id == CLIENT_ID
    finally:
        holder.execute("ROLLBACK")
        holder.close()


def test_a_write_waits_for_another_writer_instead_of_failing(db_engine, seed_client):
    holder = _holder(db_engine)
    holder.execute("BEGIN IMMEDIATE")
    holder.execute("UPDATE clients SET name = 'otro' WHERE id = ?", (CLIENT_ID,))
    release = threading.Timer(0.5, holder.execute, ("COMMIT",))
    release.start()
    try:
        db_client._touch(CLIENT_ID, ["text"])  # espera al COMMIT en vez de lanzar
    finally:
        release.join()
        holder.close()


def test_every_connection_waits_long_enough(db_engine):
    with db_engine.connect() as conn:
        assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        timeout_ms = conn.execute(text("PRAGMA busy_timeout")).scalar()
    assert timeout_ms == database.BUSY_TIMEOUT_S * 1000
