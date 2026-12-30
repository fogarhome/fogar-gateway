# ruff: noqa: F811 — los fixtures de HA se importan de test_ha_control_api
"""Toda ruta `manage` que cambia algo deja su fila en la auditoría (ADR de autorización, §2.7).

La lista sale del inventario de rutas: una ruta `manage` de escritura nueva sin su prueba en `PROBES`
rompe `test_every_manage_write_route_has_a_probe` (hay que escribir su petición válida aquí)."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import (
    AuditEventRecord,
    ConversationRecord,
    DeviceProfileRecord,
    PersonalAgentRecord,
    UserRecord,
)
from fogar_gateway.services.agent_setup import AgentSetup
from fogar_gateway.services.openclaw.closed_agents import ALL_GROUPS, create_patch
from fogar_gateway.services.plugin_updates import PluginUpdates
from fogar_gateway.services.reconnection import ConnectionState, ServiceStatus
from tests.fakes.openclaw_config import FakeConfigOpenClaw
from tests.integration.test_auth import PASSWORD, _add_user
from tests.integration.test_config_voice_api import config_file, probes  # noqa: F401 — fixtures
from tests.integration.test_ha_control_api import (  # noqa: F401 — fixtures de HA
    house,
    owner,
    ready,
)
from tests.unit.test_authz_inventory import inventory
from tests.unit.test_plugin_updates import FakeGitHub, FakeRun, no_sleep


async def _hello() -> str:
    return "0.3.0"

# MÉTODO ruta → (cliente, cabeceras de la dueña, contexto) → respuesta. Peticiones válidas que cambian algo.
PROBES = {
    "POST /home/roles": lambda c, h, x: c.post(
        "/home/roles", json={"name": "Otro", "permissions": ["chat"]}, headers=h),
    "PATCH /home/roles/{role_id}": lambda c, h, x: c.patch(
        f"/home/roles/{x['role']}", json={"permissions": []}, headers=h),
    "DELETE /home/roles/{role_id}": lambda c, h, x: c.delete(f"/home/roles/{x['role']}", headers=h),
    "DELETE /home/devices/{client_id}": lambda c, h, x: c.delete(f"/home/devices/{x['device']}", headers=h),
    "DELETE /home/devices/{client_id}/profiles/{profile_id}": lambda c, h, x: c.delete(
        f"/home/devices/{x['device']}/profiles/tv:ana", headers=h),
    "DELETE /home/ha/policies/{entity_id:path}": lambda c, h, x: c.delete(
        "/home/ha/policies/light.salon", headers=h),
    "POST /home/ha/rules": lambda c, h, x: c.post(
        "/home/ha/rules", json={"user_id": x["user"], "target": "all", "effect": "deny"}, headers=h),
    "DELETE /home/ha/rules/{rule_id}": lambda c, h, x: c.delete(f"/home/ha/rules/{x['ha_rule']}", headers=h),
    "DELETE /home/pairing/{pairing_id}": lambda c, h, x: c.delete(f"/home/pairing/{x['pairing']}", headers=h),
    "DELETE /home/users/{user_id}": lambda c, h, x: c.delete(f"/home/users/{x['user']}", headers=h),
    "POST /home/users/{user_id}/recover": lambda c, h, x: c.post(f"/home/users/{x['left']}/recover", headers=h),
    "DELETE /home/agents/{agent_id}": lambda c, h, x: c.delete("/home/agents/comun", headers=h),
    "POST /home/agents/{agent_id}/recover": lambda c, h, x: c.post("/home/agents/fuera/recover", headers=h),
    "DELETE /homes/{home_id}/vocabulary/{term_id}": lambda c, h, x: c.delete(
        f"/homes/home/vocabulary/{x['term']}", headers=h),
    "DELETE /homes/{home_id}/vocabulary/replacements/{rule_id}": lambda c, h, x: c.delete(
        f"/homes/home/vocabulary/replacements/{x['rule']}", headers=h),
    "POST /homes/{home_id}/vocabulary": lambda c, h, x: c.post(
        "/homes/home/vocabulary", json={"term": "Otro"}, headers=h),
    "POST /homes/{home_id}/vocabulary/replacements": lambda c, h, x: c.post(
        "/homes/home/vocabulary/replacements", json={"from": "a", "to": "b"}, headers=h),
    "DELETE /conversations/{conversation_id}": lambda c, h, x: c.delete("/conversations/casa", headers=h),
    "PATCH /home": lambda c, h, x: c.patch("/home", json={"name": "Casa nueva"}, headers=h),
    "PATCH /home/devices/{client_id}": lambda c, h, x: c.patch(
        f"/home/devices/{x['device']}", json={"name": "Otro nombre"}, headers=h),
    "PATCH /home/users/{user_id}": lambda c, h, x: c.patch(
        f"/home/users/{x['user']}", json={"display_name": "Cambiada"}, headers=h),
    "POST /home/devices": lambda c, h, x: c.post("/home/devices", json={"name": "Nuevo"}, headers=h),
    "POST /home/devices/{client_id}/rotate-key": lambda c, h, x: c.post(
        f"/home/devices/{x['device']}/rotate-key", headers=h),
    "POST /home/pairing": lambda c, h, x: c.post("/home/pairing", json={}, headers=h),
    "POST /home/users": lambda c, h, x: c.post(
        "/home/users", headers=h, json={"username": "tercera", "display_name": "T", "password": PASSWORD,
                                "allowed_agents": None}),
    "POST /system/services/orchestrator/reconnect": lambda c, h, x: c.post(
        "/system/services/orchestrator/reconnect", headers=x["machine"]),
    "PUT /system/config/voice": lambda c, h, x: c.put(
        "/system/config/voice", json={"stt_endpointing_ms": 0}, headers={**h, "If-Match": x["etag"]}),
    "POST /system/restart": lambda c, h, x: c.post("/system/restart", headers=h),
    "POST /system/orchestrator/plugin/install": lambda c, h, x: c.post(
        "/system/orchestrator/plugin/install", json={"version": "0.3.0", "confirm": True}, headers=h),
    "POST /system/orchestrator/isolation": lambda c, h, x: c.post(
        "/system/orchestrator/isolation", json={"confirm": True}, headers=h),
    "POST /home/users/{user_id}/agent/retry": lambda c, h, x: c.post(
        f"/home/users/{x['with_agent']}/agent/retry", headers=h),
    "POST /home/users/{user_id}/agent": lambda c, h, x: c.post(
        f"/home/users/{x['user']}/agent", json={}, headers=h),
    "POST /home/agents": lambda c, h, x: c.post(
        "/home/agents", json={"id": "otro", "name": "Otro"}, headers=h),
    "PATCH /home/agents/{agent_id}": lambda c, h, x: c.patch(
        "/home/agents/comun", json={"tools": ["web"]}, headers=h),
    "POST /home/agents/{agent_id}/retry": lambda c, h, x: c.post("/home/agents/suyo/retry", headers=h),
    "PUT /home/devices/{client_id}/profiles/{profile_id}": lambda c, h, x: c.put(
        f"/home/devices/{x['device']}/profiles/tv:ana", json={"user_id": x["user"]}, headers=h),
    "PUT /home/devices/{client_id}/tools/{tool}": lambda c, h, x: c.put(
        f"/home/devices/{x['device']}/tools/tv_power", json={"enabled": False}, headers=h),
    "PUT /home/tools/families/{family}": lambda c, h, x: c.put(
        "/home/tools/families/tv", json={"device_id": x["device"]}, headers=h),
    "PUT /home/ha/policies/{entity_id:path}": lambda c, h, x: c.put(
        "/home/ha/policies/light.salon", json={"mode": "blocked"}, headers=h),
    "PATCH /conversations/groups/{name:path}": lambda c, h, x: c.patch(
        "/conversations/groups/Trabajo", json={"name": "Otro"}, headers=h),
    "DELETE /conversations/groups/{name:path}": lambda c, h, x: c.delete(
        "/conversations/groups/Trabajo", headers=h),
    "PUT /home/users/{user_id}/password": lambda c, h, x: c.put(
        f"/home/users/{x['user']}/password", json={"password": "otra frase larga"}, headers=x["machine"]),
}


def _manage_writes() -> dict[str, str]:
    """`MÉTODO ruta` → id de la acción `manage` que no es de solo lectura, según el inventario."""
    return {
        name: action.id
        for name, actions in inventory().items()
        for action in actions
        if action != "public" and action.level == "manage" and not action.read_only
    }


def test_every_manage_write_route_has_a_probe():
    assert set(_manage_writes()) == set(PROBES), (
        "una ruta `manage` de escritura sin su prueba (o una prueba de una ruta que ya no es "
        "`manage`): añádela/quítala en PROBES"
    )


@pytest.fixture
def context(client, owner, ready, db_engine, mock_registry, admin_headers, config_file, probes, monkeypatch):
    # Con `tools:provide`: solo a un aparato que puede ofrecerlas se le da una familia del hogar.
    scopes = ["conversations:read", "conversations:write", "tools:provide"]
    device = client.post(
        "/home/devices", json={"name": "Aparato", "scopes": scopes}, headers=owner
    ).json()["id"]
    with Session(db_engine) as s:
        s.add(DeviceProfileRecord(client_id=device, profile_id="tv:ana", label="Ana"))
        s.commit()
    # Para reconectar hace falta que OpenClaw no esté conectado (si no, no hay nada que hacer).
    mock_registry.status.return_value = ServiceStatus(
        name="openclaw", state=ConnectionState.RECONNECTING, connected_at=None,
        reconnect_attempts=1, last_error=None,
    )
    # El catálogo de grupos de OpenClaw (renombrar y borrar uno).
    mock_registry.request = AsyncMock(
        return_value={"ok": True, "groups": [{"name": "Trabajo", "position": 0}]})
    # Un GitHub y un OpenClaw falsos para instalar el plugin (nunca el `openclaw` de verdad).
    client.app.state.plugin_updates = PluginUpdates(
        lambda: "0.2.1", _hello, transport=httpx.MockTransport(FakeGitHub().handler),
        command=lambda: (["/x/openclaw"], None), run=FakeRun(), sleep=no_sleep,
    )
    # A throwaway config.env and fake verifiers for the voice settings; a restart that asks nobody.
    from fogar_gateway.services import supervisor

    monkeypatch.setattr(supervisor, "detect", lambda: "systemd")
    monkeypatch.setattr(supervisor, "restart", lambda kind: True)
    etag = client.get("/system/config/voice", headers=owner).json()["etag"]
    pairing = client.post("/home/pairing", json={}, headers=owner).json()["id"]
    client.put("/home/ha/policies/light.salon", json={"mode": "all_delicate"}, headers=owner)  # que borrar
    term = client.post("/homes/home/vocabulary", json={"term": "Fogar"}, headers=owner).json()["id"]
    rule = client.post(
        "/homes/home/vocabulary/replacements", json={"from": "mine", "to": "main"}, headers=owner
    ).json()["id"]
    ha_rule = client.post(
        "/home/ha/rules", json={"role": "member", "target": "all", "effect": "deny"}, headers=owner).json()["id"]
    role = client.post("/home/roles", json={"name": "Rol", "permissions": ["chat"]}, headers=owner).json()["id"]
    entry = json.loads(create_patch("comun", "Común", "/w", "m", ALL_GROUPS, "h")["raw"])["agents"]["entries"]
    client.app.state.agent_setup = AgentSetup(FakeConfigOpenClaw({"main": {}, **entry}), AsyncMock())
    monkeypatch.setattr(client.app.state.agent_setup, "isolate", AsyncMock(return_value={"settings": []}))
    with_agent, left = _add_user(db_engine, "con-agente"), _add_user(db_engine, "se-fue")
    soon = datetime.now(UTC) + timedelta(days=1)
    with Session(db_engine) as s:
        s.add(PersonalAgentRecord(agent_id="suyo", user_id=with_agent, reason="agent_changed"))
        s.add(ConversationRecord(id="casa", client_id=device, agent="main",
                                 session_key="agent:main:fogar-casa", kind="created"))
        s.add(PersonalAgentRecord(agent_id="comun", shared=True, state="ready", workspace="/w"))
        s.add(PersonalAgentRecord(agent_id="fuera", shared=True, reason="removed", workspace="/f", purge_at=soon))
        s.get(UserRecord, left).purge_at = soon
        s.commit()

    async def deleted(conversation, record):
        await record()  # OpenClaw, en tests/integration/harness/test_conversation_delete.py

    monkeypatch.setattr(client.app.state.conversation_deletion, "delete", deleted)
    return {
        "with_agent": with_agent, "left": left, "role": role, "device": device, "pairing": pairing, "machine": admin_headers, "etag": etag,
        "user": _add_user(db_engine, "otra"), "term": term, "rule": rule, "ha_rule": ha_rule,
    }


def _count(db_engine, action: str) -> int:
    with Session(db_engine) as s:
        return len(s.exec(select(AuditEventRecord).where(
            AuditEventRecord.action == action, AuditEventRecord.effect == "allow")).all())


@pytest.mark.parametrize("route", sorted(PROBES))
def test_a_manage_write_leaves_its_row(client, owner, context, db_engine, route):
    action = _manage_writes()[route]
    before = _count(db_engine, action)
    r = PROBES[route](client, owner, context)
    assert r.status_code < 300, (route, r.status_code, r.text)
    assert _count(db_engine, action) == before + 1, f"{route} no dejó su fila `{action}`"


def test_the_probe_notices_a_route_that_leaves_no_row(client, owner, context, db_engine, monkeypatch):
    from unittest.mock import AsyncMock

    from fogar_gateway.api import system_routes

    route = "POST /system/services/orchestrator/reconnect"
    monkeypatch.setattr(system_routes, "audit_required", AsyncMock())  # la ruta ya no apunta
    before = _count(db_engine, _manage_writes()[route])
    assert PROBES[route](client, owner, context).status_code < 300
    assert _count(db_engine, _manage_writes()[route]) == before  # y el recuento lo ve
