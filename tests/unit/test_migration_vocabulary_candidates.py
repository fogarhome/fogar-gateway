"""Migration 50a0e1f0000c (G2): the `vocabulary_candidates` counters."""

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from fogar_gateway.core.config import settings
from fogar_gateway.db import database
from fogar_gateway.db.models import UserRecord


def test_migration_vocabulary_candidates(tmp_path, monkeypatch):
    """Upgrade creates the table (empty, CASCADE on the person and the home, one row per person,
    kind and pair of case-folded texts), downgrade drops it and it comes back."""
    from alembic import command

    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'candidates.db'}")
    monkeypatch.setattr(database, "CREATE_DB", True)
    database._engine = None
    cfg = database._alembic_config()
    command.upgrade(cfg, "50a0e1f0000b")
    engine = database.get_engine()
    with engine.connect() as c:
        assert "vocabulary_candidates" not in inspect(c).get_table_names()
    database.run_migrations()
    with engine.connect() as c:
        insp = inspect(c)
        assert "vocabulary_candidates" in insp.get_table_names()
        fks = {
            fk["constrained_columns"][0]: fk for fk in insp.get_foreign_keys("vocabulary_candidates")
        }
        assert fks["home_id"]["referred_table"] == "homes"
        assert fks["user_id"]["referred_table"] == "users"
        assert all(fk["options"].get("ondelete") == "CASCADE" for fk in fks.values())

    with Session(engine) as s:
        s.add(UserRecord(id="ana", username="ana", display_name="Ana", password_hash="x"))
        s.commit()
    insert = (
        "INSERT INTO vocabulary_candidates (home_id, user_id, kind, heard, heard_key, term, "
        "term_key, count, first_seen, last_seen) VALUES ('home', 'ana', 'vocabulary', 'Mine', "
        "'mine', 'main', 'main', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
    )
    with engine.begin() as c:
        c.execute(text(insert))
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(text(insert))

    command.downgrade(cfg, "50a0e1f0000b")
    with engine.connect() as c:
        assert "vocabulary_candidates" not in inspect(c).get_table_names()
    database.run_migrations()
    with engine.connect() as c:
        assert "vocabulary_candidates" in inspect(c).get_table_names()
