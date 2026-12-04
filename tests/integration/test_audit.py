"""`audit_events` (ADR de autorización, §2.7): qué se guarda, qué nunca, el límite de deny y la
poda por edad."""

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import AuditEventRecord
from fogar_gateway.services import audit
from fogar_gateway.services.authz import ACTIONS, Actor, Decision, authorize

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def _actor(user="u1", device="d1", channel="http", **kw) -> Actor:
    return Actor(
        "person", "admin", "home", user, device, frozenset({"home:admin"}), channel, "trace-1", **kw
    )


def _rows(engine) -> list[AuditEventRecord]:
    with Session(engine) as s:
        return list(s.exec(select(AuditEventRecord).order_by(AuditEventRecord.id)).all())


def test_records_the_whole_identity_and_the_decision(db_engine):
    actor = Actor(
        "person", "admin", "home", "u1", "d1", frozenset({"home:admin"}), "agent", "trace-9",
        agent_id="main", run_id="run-1",
    )
    decision = Decision("deny", "agent_ceiling", "sensitive", "ha.entity.act.delicate")
    assert audit.record_audit(
        actor, decision, resource_type="ha_entity", resource_id="lock.entrada", outcome="denied",
        duration_ms=7, conversation_id="c1", provider_device_id="tv", target="lock.unlock",
        call_id="call-1", detail={"origin": "lan", "fp": "ab12cd34"}, now=NOW,
    )
    [row] = _rows(db_engine)
    assert (row.trace_id, row.home_id, row.actor_kind, row.user_id, row.role, row.device_id,
            row.channel, row.agent_id, row.run_id) == (
        "trace-9", "home", "person", "u1", "admin", "d1", "agent", "main", "run-1")
    assert (row.action, row.level, row.effect, row.reason, row.resource_type, row.resource_id,
            row.outcome, row.duration_ms) == (
        "ha.entity.act.delicate", "sensitive", "deny", "agent_ceiling", "ha_entity", "lock.entrada",
        "denied", 7)
    assert (row.conversation_id, row.provider_device_id, row.target, row.call_id) == (
        "c1", "tv", "lock.unlock", "call-1")
    assert json.loads(row.detail or "") == {"fp": "ab12cd34", "origin": "lan"}
    assert row.ts.replace(tzinfo=UTC) == NOW


def test_detail_only_keeps_whitelisted_short_scalars(db_engine):
    decision = authorize(_actor(), ACTIONS["system.admin_token.use"])
    audit.record_audit(
        _actor(), decision,
        detail={
            "password": "hunter2", "token": "secreto", "args": {"a": 1}, "text": "hola",
            "origin": "x" * 500, "fp": 12345, "method": "GET", "route": ["no", "escalar"],
        },
    )
    [row] = _rows(db_engine)
    stored = json.loads(row.detail or "")
    assert set(stored) == {"origin", "fp"} and stored["fp"] == 12345
    assert len(stored["origin"]) == 64
    assert "hunter2" not in (row.detail or "") and "secreto" not in (row.detail or "")


def test_detail_with_nothing_allowed_is_null(db_engine):
    audit.record_audit(_actor(), authorize(_actor(), ACTIONS["home.users.list"]), detail={"x": "y"})
    assert _rows(db_engine)[0].detail is None


def test_long_text_is_cut(db_engine):
    audit.record_audit(
        _actor(), authorize(_actor(), ACTIONS["home.users.list"]), resource_id="x" * 1000, target="y" * 1000
    )
    [row] = _rows(db_engine)
    assert len(row.resource_id or "") == 128 and len(row.target or "") == 128


def test_deny_rows_are_limited_per_actor_and_minute(db_engine):
    deny = Decision("deny", "insufficient_role", "manage", "home.users.update")
    results = [audit.record_audit(_actor(), deny, now=NOW) for _ in range(audit.DENY_ROWS_PER_MINUTE + 5)]
    assert results == [True] * audit.DENY_ROWS_PER_MINUTE + [False] * 5
    assert audit.counters["dropped_deny"] == 5
    # Otro actor, no. Una fila permitida, tampoco. Otro minuto, vuelve a contar.
    assert audit.record_audit(_actor(user="u2", device="d2"), deny, now=NOW)
    assert audit.record_audit(_actor(), authorize(_actor(), ACTIONS["home.users.list"]), now=NOW)
    assert audit.record_audit(_actor(), deny, now=NOW + timedelta(minutes=1))
    # + la fila resumen de los 5 descartados, escrita al cambiar de minuto
    assert len(_rows(db_engine)) == audit.DENY_ROWS_PER_MINUTE + 3 + 1


def test_the_deny_limit_is_per_action_and_suppressed_ones_leave_a_summary(db_engine):
    flood = Decision("deny", "insufficient_role", "manage", "home.users.update")
    other = Decision("deny", "insufficient_role", "manage", "home.devices.update")
    for _ in range(audit.DENY_ROWS_PER_MINUTE + 7):
        audit.record_audit(_actor(), flood, now=NOW)
    # 30 denies de una acción no ocultan el de otra
    assert audit.record_audit(_actor(), other, now=NOW)
    assert audit.counters["dropped_deny"] == 7
    assert not [r for r in _rows(db_engine) if r.action == audit.SUPPRESSED_ACTION]  # aún en el minuto
    # El primer apunte del minuto siguiente (aunque sea un allow) deja el resumen.
    audit.record_audit(
        _actor(), authorize(_actor(), ACTIONS["home.users.list"]), now=NOW + timedelta(minutes=1)
    )
    [summary] = [r for r in _rows(db_engine) if r.action == audit.SUPPRESSED_ACTION]
    assert (summary.effect, summary.reason, summary.level, summary.actor_kind) == (
        "deny", "rate_limited", "manage", "system")
    assert json.loads(summary.detail or "") == {"suppressed": 7}
    # y no se repite
    audit.record_audit(_actor(), flood, now=NOW + timedelta(minutes=2))
    assert len([r for r in _rows(db_engine) if r.action == audit.SUPPRESSED_ACTION]) == 1


def test_prune_is_by_age_only_with_the_decided_retention(db_engine):
    def put(days, effect, level):
        d = Decision(effect, "insufficient_role" if effect == "deny" else None, level, f"t.{level}")
        audit.record_audit(_actor(), d, now=NOW - timedelta(days=days))

    put(200, "allow", "manage")  # más de 180: fuera
    put(200, "deny", "operate")  # más de 180: fuera
    put(40, "allow", "operate")  # operate permitido, más de 30: fuera
    put(40, "allow", "read")  # idem
    put(40, "allow", "sensitive")  # sensitive: se queda 180
    put(40, "allow", "manage")  # manage: se queda 180
    put(40, "deny", "operate")  # deny: se queda 180
    put(10, "allow", "operate")  # reciente: se queda
    assert audit.prune(NOW) == 4
    left = sorted((r.effect, r.level) for r in _rows(db_engine))
    assert left == sorted([
        ("allow", "sensitive"), ("allow", "manage"), ("deny", "operate"), ("allow", "operate"),
    ])
    assert audit.prune(NOW) == 0


async def test_audit_never_raises_and_counts_by_type(db_engine, monkeypatch, caplog):
    def boom(*_a, **_k):
        raise RuntimeError("texto que no debe salir")

    monkeypatch.setattr(audit, "record_audit", boom)
    with caplog.at_level(logging.DEBUG, logger=audit.__name__):
        await audit.audit(_actor(), authorize(_actor(), ACTIONS["home.users.list"]))
    assert audit.counters["failed"] == 1
    assert "RuntimeError" in caplog.text and "texto que no debe salir" not in caplog.text


async def test_audit_writes_through_a_thread(db_engine):
    await audit.audit(_actor(), authorize(_actor(), ACTIONS["home.users.list"]), outcome="ok")
    assert [r.outcome for r in _rows(db_engine)] == ["ok"]


def test_worth_recording():
    admin, agent = _actor(), _actor(channel="agent")
    op = Decision("allow", None, "operate", "t")
    assert not audit.worth_recording(admin, op)  # operate permitido por HTTP: solo log
    assert not audit.worth_recording(admin, Decision("allow", None, "read", "t"))
    assert audit.worth_recording(agent, op)  # todo lo del agente
    assert audit.worth_recording(admin, Decision("deny", "not_exposed", "operate", "t"))
    assert audit.worth_recording(admin, Decision("allow", None, "sensitive", "t"))
    assert audit.worth_recording(admin, Decision("confirm", None, "sensitive", "t"))
    assert audit.worth_recording(admin, Decision("allow", None, "manage", "t"))


@pytest.mark.parametrize("name", ["home_actions", "tool_calls"])
def test_the_old_tables_stay(db_engine, name):
    from sqlalchemy import inspect

    assert name in inspect(db_engine).get_table_names()
