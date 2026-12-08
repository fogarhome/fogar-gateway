"""Cada llamada del agente deja su fila en `audit_events` (ADR 2026-12-04 §2.6, §2.7): la
escritura real contra una BD, sin argumentos ni resultados."""

import asyncio

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from fogar_gateway.db import database
from fogar_gateway.db.models import AuditEventRecord
from fogar_gateway.services import audit as audit_mod
from fogar_gateway.services.tools import calls as calls_mod
from tests.unit.test_tools_calls import HOUSE_SK, MINE_SK, Env, call, client, spec, until_published


@pytest.fixture()
def engine(monkeypatch, tmp_path):
    eng = create_engine(
        f"sqlite:///{tmp_path / 'gateway.db'}", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(eng)
    monkeypatch.setattr(database, "_engine", eng)
    yield eng
    eng.dispose()


def _rows(engine) -> list[AuditEventRecord]:
    with Session(engine) as s:
        return list(s.exec(select(AuditEventRecord)).all())


async def test_a_denied_sensitive_call_is_audited_with_every_id(monkeypatch, engine):
    env = Env(monkeypatch)
    monkeypatch.setattr(calls_mod, "audit", audit_mod.audit)  # el real, contra la BD
    env.provide(client(), spec(level="sensitive"))
    env.turn(MINE_SK)
    env.identity = ("owner", frozenset({"home:admin"}))  # ni un owner en su privado
    res = await env.calls.handle(call(args={"action": "argumento-secreto"}, sk=MINE_SK))
    assert res.error == "not_approved"  # a sensitive call with no approval behind it
    [row] = _rows(engine)
    assert (row.actor_kind, row.role, row.user_id, row.device_id) == ("person", "owner", "u1", "phone")
    assert (row.channel, row.agent_id, row.run_id, row.trace_id) == ("agent", "main", "r1", "turn-1")
    assert (row.action, row.level, row.effect, row.reason) == (
        "tools.call.sensitive", "sensitive", "deny", "agent_ceiling",
    )
    assert (row.target, row.resource_type, row.resource_id) == ("tv_netflix", "tool", "tv_netflix")
    assert (row.conversation_id, row.provider_device_id, row.call_id) == ("mine", "tv1", "plugin-1")
    assert row.outcome == "not_approved" and isinstance(row.duration_ms, int)
    assert "secreto" not in repr(row.model_dump())


async def test_an_allowed_call_is_audited_too(monkeypatch, engine):
    env = Env(monkeypatch)
    monkeypatch.setattr(calls_mod, "audit", audit_mod.audit)
    dev = env.provide(client())
    task = asyncio.create_task(env.calls.handle(call(sk=HOUSE_SK)))
    ev = await until_published(dev)
    env.calls.resolve("tv1", ev["call_id"], {"ok": True, "result": "resultado-secreto"})
    await task
    [row] = _rows(engine)  # `worth_recording`: todo lo del canal `agent`, también lo permitido
    assert (row.actor_kind, row.role, row.effect, row.reason) == ("unknown", "member", "allow", None)
    assert (row.action, row.outcome, row.channel) == ("tools.call.operate", "ok", "agent")
    assert "secreto" not in repr(row.model_dump())
