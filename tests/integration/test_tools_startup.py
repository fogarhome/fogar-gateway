"""Arranque, estado y poda de las herramientas de los aparatos (#480, tarea 8)."""

import asyncio
import time
from unittest.mock import AsyncMock

import pytest
from starlette.testclient import TestClient

from fogar_gateway.api import tools_routes
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from fogar_gateway.services.tools.plugin_link import PluginLink
from tests.integration.conftest import ADMIN_TOKEN, _configure_app_mocks

ADMIN = {"x-admin-token": ADMIN_TOKEN}


def _wait(predicate, seconds: float = 3.0) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, "no ocurrió a tiempo"
        time.sleep(0.01)


def test_state_reports_plugin_missing(mock_services, mock_registry, seed_client, monkeypatch):
    # OpenClaw contesta INVALID_REQUEST a un método que nadie registró: no hay plugin.
    mock_registry.request = AsyncMock(
        side_effect=OrchestratorRequestError("orchestrator_error", upstream_code="INVALID_REQUEST")
    )
    _configure_app_mocks(mock_registry, monkeypatch)
    from fogar_gateway.main import app

    with TestClient(app) as client:
        def tools() -> dict:
            return client.get("/system/state", headers=ADMIN).json()["tools"]

        _wait(lambda: tools()["status"] == "missing")
        assert tools() == {
            "status": "missing", "version": None, "families": {}, "unknown_tools": [], "devices": 0,
            "latest": None, "job": None,
        }


def test_state_reports_the_plugin_and_its_devices(
    mock_services, mock_registry, seed_client, monkeypatch
):
    async def request(method, *args, **kwargs):
        if method == "fogar.hello":
            return {"version": "0.1.0", "families": {"tv": ["tv_open"]}}
        if method == "fogar.nextCall":
            await asyncio.sleep(0.05)  # una espera larga de verdad: cede el turno al loop
            return {"call": None}
        return {"ok": True}

    mock_registry.request = AsyncMock(side_effect=request)
    _configure_app_mocks(mock_registry, monkeypatch)
    from fogar_gateway.main import app

    with TestClient(app) as client:
        def tools() -> dict:
            return client.get("/system/state", headers=ADMIN).json()["tools"]

        _wait(lambda: tools()["status"] == "ok")
        assert tools()["version"] == "0.1.0" and tools()["families"] == {"tv": ["tv_open"]}
        assert tools()["devices"] == 0


def test_startup_loads_family_owners_and_disabled_tools(
    mock_services, mock_registry, seed_client, db_engine, monkeypatch
):
    # Lo que decidió un admin sobrevive a un reinicio: la familia `tv` sigue siendo del aparato
    # guardado (no del primero que llegue) y lo desactivado sigue desactivado.
    from sqlmodel import Session

    from fogar_gateway.db.models import DisabledToolRecord, ToolFamilyRecord
    from tests.integration.conftest import CLIENT_ID

    with Session(db_engine) as s:
        s.add(ToolFamilyRecord(home_id="home", family="tv", client_id=CLIENT_ID, assigned=True))
        s.add(DisabledToolRecord(client_id=CLIENT_ID, tool="tv_open"))
        s.commit()
    _configure_app_mocks(mock_registry, monkeypatch)
    from fogar_gateway.main import app

    with TestClient(app):
        catalog = app.state.tool_catalog
        assert catalog.owner_of("tv") == CLIENT_ID
        assert catalog._disabled == {CLIENT_ID: frozenset({"tv_open"})}


def test_lifespan_closes_plugin_link(mock_services, mock_registry, seed_client, monkeypatch):
    order: list[str] = []
    real_aclose = PluginLink.aclose

    async def link_aclose(self):
        order.append("plugin")
        await real_aclose(self)

    async def openclaw_close():
        order.append("openclaw")

    monkeypatch.setattr(PluginLink, "aclose", link_aclose)
    _configure_app_mocks(mock_registry, monkeypatch)
    mock_registry.close = AsyncMock(side_effect=openclaw_close)
    from fogar_gateway.main import app

    with TestClient(app):
        link = app.state.tool_link
        prune = app.state.tools_prune
        assert isinstance(prune, asyncio.Task) and not prune.done()
        assert app.state.tool_catalog.on_change is not None
    assert order == ["plugin", "openclaw"]  # el enlace se cierra antes que OpenClaw
    assert link._supervisor is not None and link._supervisor.done()
    assert prune.cancelled()


def test_ha_tools_are_registered_at_startup_but_not_offered_without_ha(
    mock_services, mock_registry, seed_client, monkeypatch
):
    _configure_app_mocks(mock_registry, monkeypatch)
    from fogar_gateway.main import app

    with TestClient(app):
        catalog = app.state.tool_catalog
        assert "ha" in catalog.reserved_families()
        # HA is not connected: none of the three is on offer to the plugin (C1).
        names = {spec.name for _, spec, _ in catalog.snapshot(time.monotonic())}
        assert not names & {"ha_overview", "ha_search", "ha_act"}
        assert app.state.ha_home.on_ready_change == catalog.notify_changed
    assert app.state.ha_home.on_ready_change is None  # unhooked at shutdown


async def test_prune_loop_prunes_and_survives_a_failure(monkeypatch, caplog):
    calls: list[int] = []

    def prune(now):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("texto que no sale")
        return 3

    sleeps = 0

    async def sleep(seconds):
        nonlocal sleeps
        assert seconds == tools_routes.CALLS_PRUNE_EVERY_S
        sleeps += 1
        if sleeps == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(tools_routes.store, "prune", prune)
    monkeypatch.setattr(tools_routes, "_sleep", sleep)
    with caplog.at_level("INFO", logger=tools_routes.logger.name), pytest.raises(
        asyncio.CancelledError
    ):
        await tools_routes.prune_calls_loop()
    assert len(calls) == 2
    assert "RuntimeError" in caplog.text and "texto que no sale" not in caplog.text
    assert "podado n=3" in caplog.text
