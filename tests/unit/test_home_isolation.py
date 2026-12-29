"""La conversación del hogar solo se atiende con OpenClaw aislando las conversaciones
(`tools.sessions.visibility: self`): la lectura de la configuración y su caché."""

import asyncio
import logging

import pytest

from fogar_gateway.services import home_isolation
from fogar_gateway.services.home_isolation import (
    ISOLATION_UNKNOWN_ERROR,
    NOT_ISOLATED_ERROR,
    HomeIsolationGuard,
)
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from fogar_gateway.services.openclaw.closed_agents import home_isolation as decide
from fogar_gateway.services.openclaw.models import GatewayInfo

FULL = ["operator.read", "operator.write", "operator.admin"]


def _tools(visibility=None, **more) -> dict:
    sessions = {} if visibility is None else {"visibility": visibility}
    return {"tools": {"sessions": sessions, **more}}


@pytest.mark.parametrize(
    ("config", "scopes", "state"),
    [
        (_tools("self"), FULL, "isolated"),
        (_tools("self"), ["operator.read"], "isolated"),  # lo que se ve basta
        (_tools("self"), None, "isolated"),
        # Apagar solo `agentToAgent` no basta; `agent` deja la privada de otra persona de un agente común.
        (_tools("agent", agentToAgent={"enabled": False}), FULL, "not_isolated"),
        (_tools("all"), FULL, "not_isolated"),
        (_tools("tree"), FULL, "not_isolated"),
        (_tools(["self"]), FULL, "not_isolated"),
        (_tools(None), FULL, "not_isolated"),  # sin poner: lo de fábrica, abierto
        ({"agents": {}}, ["operator.write"], "not_isolated"),
        # Sin `operator.write`/`admin` OpenClaw no enseña `tools.sessions`: no se sabe.
        (_tools(None), ["operator.read"], "unknown"),
        (_tools(None), None, "unknown"),
        (None, FULL, "unknown"),
        ("config", FULL, "unknown"),
        # Con `agentToAgent` encendido (lo de fábrica), la lista `send` de un agente escribe en sesiones
        # de otros agentes aunque `visibility` sea `self` (2026.12.5).
        ({**_tools("self"), "agents": {"entries": {"main": {"tools": {"agentToAgent": {"send": ["*"]}}}}}},
         FULL, "not_isolated"),
        ({**_tools("self"), "agents": {"list": [{"id": "main", "tools": {"agentToAgent": {"send": ["luis"]}}}]}},
         FULL, "not_isolated"),
        ({**_tools("self", agentToAgent={"enabled": True}),
          "agents": {"entries": {"main": {"tools": {"agentToAgent": {"send": ["*"]}}}}}}, FULL, "not_isolated"),
        ({**_tools("self", agentToAgent={"enabled": False}),  # apagado, la lista no vale
          "agents": {"entries": {"main": {"tools": {"agentToAgent": {"send": ["*"]}}}}}}, FULL, "isolated"),
        ({**_tools("self"), "agents": {"entries": {"main": {"tools": {"agentToAgent": {"send": []}}}}}},
         FULL, "isolated"),
    ],
)
def test_only_visibility_self_serves_the_house(config, scopes, state):
    assert decide(config, scopes) == state


class FakeOpenClaw:
    def __init__(self, config=None, scopes=FULL) -> None:
        self.config = config if config is not None else _tools("self")
        self.gateway_info = GatewayInfo("main", 0, 0, ["main"], scopes)
        self.reads = 0
        self.error: Exception | None = None
        self.gate: asyncio.Event | None = None
        self.applied = True

    async def request(self, method: str, params: dict, timeout: float = 10.0) -> dict:
        assert method == "config.get"
        self.reads += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.error is not None:
            raise self.error
        return {"config": self.config, "hash": "h", "configRevisionHash": "r2",
                "appliedConfigHash": "r2" if self.applied else "r1"}


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_the_first_turn_reads_and_the_next_ones_use_the_answer():
    oc = FakeOpenClaw()
    guard = HomeIsolationGuard(oc)
    assert [await guard.refusal() for _ in range(5)] == [None] * 5
    assert oc.reads == 1


async def test_not_isolated_is_refused_with_its_code_and_a_warning_without_content(caplog):
    oc = FakeOpenClaw(_tools("all"))
    guard = HomeIsolationGuard(oc)
    with caplog.at_level(logging.WARNING, logger=home_isolation.__name__):
        assert await guard.refusal() == NOT_ISOLATED_ERROR
        assert await guard.refusal() == NOT_ISOLATED_ERROR
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "tools.sessions.visibility" in warnings[0].getMessage()


async def test_a_change_of_configuration_is_read_again_and_the_next_turn_uses_it():
    oc = FakeOpenClaw(_tools("all"))
    guard = HomeIsolationGuard(oc)
    assert await guard.refusal() == NOT_ISOLATED_ERROR
    oc.config = _tools("self")
    guard.changed()  # `config.changed`
    await _settle()
    assert await guard.refusal() is None
    assert oc.reads == 2


async def test_a_change_while_reading_reads_once_more():
    oc = FakeOpenClaw(_tools("all"))
    guard = HomeIsolationGuard(oc)
    oc.gate = asyncio.Event()
    guard.changed()
    await _settle()
    oc.config = _tools("self")
    guard.changed()  # la lectura en marcha pudo ver lo de antes
    oc.gate.set()
    await _settle()
    assert guard.state == "isolated" and oc.reads == 2


async def test_what_the_panel_just_read_counts_at_once():
    oc = FakeOpenClaw(_tools("all"))
    guard = HomeIsolationGuard(oc)
    assert await guard.refusal() == NOT_ISOLATED_ERROR
    guard.set("isolated")
    assert await guard.refusal() is None


async def test_a_reconnection_forgets_the_answer():
    oc = FakeOpenClaw()
    guard = HomeIsolationGuard(oc)
    assert await guard.refusal() is None
    oc.config = _tools("agent")  # otro OpenClaw, o el mismo reiniciado con otra configuración
    guard.reconnected()
    assert await guard.refusal() == NOT_ISOLATED_ERROR


@pytest.mark.parametrize(
    "error", [OrchestratorRequestError("orchestrator_error"), RuntimeError("rara"), None]
)
async def test_a_configuration_that_cannot_be_read_stops_the_house_with_another_code(error):
    oc = FakeOpenClaw("no es un dict" if error is None else None)
    oc.error = error
    guard = HomeIsolationGuard(oc)
    assert await guard.refusal() == ISOLATION_UNKNOWN_ERROR


async def test_a_read_that_times_out_with_the_connection_alive_stops_the_house():
    oc = FakeOpenClaw()
    oc.error = OrchestratorRequestError("orchestrator_unavailable", timed_out=True)
    guard = HomeIsolationGuard(oc)
    assert await guard.refusal() == ISOLATION_UNKNOWN_ERROR


@pytest.mark.parametrize("state", ["isolated", "not_isolated"])
@pytest.mark.parametrize(
    "error", [OrchestratorRequestError("orchestrator_unavailable", timed_out=True), RuntimeError("rara")]
)
async def test_a_read_that_fails_keeps_the_last_answer(state, error, monkeypatch):
    """OpenClaw ocupado un momento no para una casa aislada ni abre una que no lo estaba; el turno siguiente
    vuelve a leer."""
    clock = [1000.0]
    monkeypatch.setattr(home_isolation.time, "monotonic", lambda: clock[0])
    oc = FakeOpenClaw(_tools("self" if state == "isolated" else "all"))
    guard = HomeIsolationGuard(oc)
    await guard.refresh()
    oc.error = error
    await guard.refresh()
    assert guard.state == state
    oc.error = None
    clock[0] += 1
    await guard.refusal()
    await _settle()
    assert oc.reads == 3


async def test_a_read_that_fails_after_a_change_stops_the_house():
    """Tras `config.changed` no se sirve con lo de antes sin haber visto el cambio; una lectura buena
    lo arregla."""
    oc = FakeOpenClaw()
    guard = HomeIsolationGuard(oc)
    assert await guard.refusal() is None
    oc.config = _tools("all")
    oc.error = OrchestratorRequestError("orchestrator_unavailable", timed_out=True)
    guard.changed()  # `config.changed`
    await _settle()
    assert await guard.refusal() == ISOLATION_UNKNOWN_ERROR
    oc.config, oc.error = _tools("self"), None
    await guard.refresh()
    assert await guard.refusal() is None


@pytest.mark.parametrize(
    ("before", "saved", "state"),
    [
        ("isolated", "isolated", "isolated"),  # otro ajuste cualquiera: `config.changed` llega antes de aplicar
        (None, "isolated", "not_isolated"),
        ("not_isolated", "isolated", "not_isolated"),
        ("unknown", "isolated", "not_isolated"),
        ("isolated", "not_isolated", "not_isolated"),
        ("isolated", "unknown", "unknown"),
    ],
)
async def test_saved_but_not_applied_only_holds_back_the_step_to_isolated(before, saved, state):
    guard = HomeIsolationGuard(FakeOpenClaw())
    guard.state = before
    try:
        guard.set(saved, applied=False)
        assert guard.state == state
    finally:
        guard.close()


async def test_an_unrelated_change_saved_but_not_applied_keeps_an_isolated_house():
    oc = FakeOpenClaw()
    guard = HomeIsolationGuard(oc)
    assert await guard.refusal() is None
    oc.config, oc.applied = {**_tools("self"), "models": {"x": 1}}, False
    try:
        await guard.refresh()
        assert await guard.refusal() is None
    finally:
        guard.close()


async def test_only_one_reread_waits_while_saved_but_not_applied(monkeypatch):
    monkeypatch.setattr(home_isolation, "PENDING_S", 0.05)
    oc = FakeOpenClaw(_tools("all"))
    oc.applied = False
    guard = HomeIsolationGuard(oc)
    await guard.refresh()
    for _ in range(9):  # «Mirar otra vez» en el panel, muchas veces
        guard.set("not_isolated", applied=False)
    await asyncio.sleep(0.08)
    await _settle()
    assert oc.reads == 2
    guard.close()  # también la relectura que esperaba
    await asyncio.sleep(0.08)
    assert oc.reads == 2


async def test_saved_but_not_applied_waits_and_is_read_again_soon(monkeypatch):
    monkeypatch.setattr(home_isolation, "PENDING_S", 0.0)
    oc = FakeOpenClaw(_tools("all"))
    guard = HomeIsolationGuard(oc)
    assert await guard.refusal() == NOT_ISOLATED_ERROR
    oc.config, oc.applied = _tools("self"), False  # guardado; OpenClaw sigue con lo de antes
    await guard.refresh()
    assert await guard.refusal() == NOT_ISOLATED_ERROR
    oc.applied = True
    await asyncio.sleep(0.01)
    await _settle()
    assert await guard.refusal() is None


async def test_what_the_panel_saved_but_openclaw_did_not_apply_is_read_again(monkeypatch):
    monkeypatch.setattr(home_isolation, "PENDING_S", 0.0)
    oc = FakeOpenClaw()
    guard = HomeIsolationGuard(oc)
    guard.set("not_isolated", applied=False)
    await asyncio.sleep(0.01)
    await _settle()
    assert guard.state == "isolated" and oc.reads == 1


async def test_with_openclaw_down_nothing_is_decided_here():
    """Enviar falla por sí solo (`orchestrator_unavailable`); al volver se lee."""
    oc = FakeOpenClaw()
    oc.error = OrchestratorRequestError("orchestrator_unavailable")
    guard = HomeIsolationGuard(oc)
    assert await guard.refusal() is None and guard.state is None
    oc.error = None
    assert await guard.refusal() is None and guard.state == "isolated"


async def test_an_old_answer_is_read_again_in_the_background(monkeypatch):
    oc = FakeOpenClaw(_tools("all"))
    guard = HomeIsolationGuard(oc)
    clock = [1000.0]
    monkeypatch.setattr(home_isolation.time, "monotonic", lambda: clock[0])
    assert await guard.refusal() == NOT_ISOLATED_ERROR
    oc.config = _tools("self")  # arreglado a mano en OpenClaw, sin `config.changed`
    clock[0] += home_isolation.RETRY_S + 1
    assert await guard.refusal() == NOT_ISOLATED_ERROR  # este turno no espera
    await _settle()
    assert await guard.refusal() is None
    clock[0] += home_isolation.RETRY_S + 1  # aislado, se vuelve a mirar mucho más tarde
    await guard.refusal()
    await _settle()
    assert oc.reads == 2
