# ruff: noqa: F811 — los fixtures se importan de test_tools_routes
"""`/system/orchestrator/plugin`: ver las versiones del plugin Fogar e instalar una oficial, con un
GitHub y un OpenClaw falsos (nunca el `openclaw` de verdad)."""

import json
import time
from types import SimpleNamespace

import httpx
import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import AuditEventRecord, ClientRecord
from fogar_gateway.services.audit import AuditUnavailable
from fogar_gateway.services.auth import hash_key
from fogar_gateway.services.plugin_updates import PluginUpdates
from tests.integration.conftest import ADMIN_TOKEN
from tests.integration.test_auth import _add_user
from tests.integration.test_tools_routes import ADMIN_SCOPES, member, owner  # noqa: F401
from tests.unit.test_plugin_updates import FakeGitHub, FakeRun, no_sleep, package

MACHINE = {"x-admin-token": ADMIN_TOKEN}
INSTALL = "/system/orchestrator/plugin/install"
ACTION = "system.orchestrator.plugin.install"


@pytest.fixture
def plugin(client):
    gh, run = FakeGitHub(), FakeRun()
    hello = {"version": "0.3.0"}

    async def say_hello() -> str | None:
        return hello["version"]

    updates = PluginUpdates(
        lambda: "0.2.1", say_hello, transport=httpx.MockTransport(gh.handler),
        command=lambda: (["/x/openclaw"], None), run=run, sleep=no_sleep,
    )
    client.app.state.plugin_updates = updates
    return SimpleNamespace(gh=gh, run=run, updates=updates, hello=hello)


def _device(db_engine, cid: str, scopes: list[str], role: str | None) -> dict:
    key = f"key-{cid}"
    user = _add_user(db_engine, cid, role) if role else None
    with Session(db_engine) as s:
        s.add(ClientRecord(id=cid, name=cid, key_hash=hash_key(key), user_id=user,
                           scopes=json.dumps(scopes)))
        s.commit()
    return {"authorization": f"Bearer {key}"}


@pytest.fixture
def admin_without_home_admin(db_engine):
    return _device(db_engine, "admin-sin", ["home:read", "conversations:read"], "admin")


@pytest.fixture
def household(db_engine):
    return _device(db_engine, "salon", ADMIN_SCOPES, None)  # sin persona: nunca admin


def _rows(db_engine) -> list[AuditEventRecord]:
    with Session(db_engine) as s:
        return list(s.exec(select(AuditEventRecord).where(AuditEventRecord.action == ACTION)).all())


def _wait_job(client, headers) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = client.get("/system/orchestrator/plugin", headers=headers).json()["job"]
        if job and job["status"] != "installing":
            return job
        time.sleep(0.01)
    raise AssertionError("la instalación no acabó")


def test_owner_sees_installed_and_available(client, owner, plugin):
    r = client.get("/system/orchestrator/plugin", headers=owner)
    assert r.status_code == 200
    body = r.json()
    assert body["installed"] == "0.2.1" and body["latest"] == "0.3.0"
    assert [v["version"] for v in body["available"]] == ["0.3.0", "0.2.1"]
    assert body["can_install"] is True and body["job"] is None
    assert plugin.run.argv == []  # ver no instala nada


def test_check_forces_github_once_a_minute(client, owner, plugin):
    client.get("/system/orchestrator/plugin", headers=owner)
    assert client.post("/system/orchestrator/plugin/check", headers=owner).status_code == 200
    client.post("/system/orchestrator/plugin/check", headers=owner)
    assert len(plugin.gh.seen) == 2  # el GET y un solo «comprobar ahora»


def test_github_down_answers_with_a_warning(client, owner, plugin):
    plugin.gh.down = True
    body = client.get("/system/orchestrator/plugin", headers=owner).json()
    assert body["warning"] == "github_unavailable" and body["available"] == []


def test_install_runs_in_background_and_audits_first(client, owner, plugin, db_engine):
    r = client.post(INSTALL, json={"version": "0.3.0", "confirm": True}, headers=owner)
    assert r.status_code == 202, r.text
    assert r.json()["job"]["status"] == "installing"
    rows = _rows(db_engine)
    assert len(rows) == 1 and rows[0].effect == "allow" and rows[0].target == "0.3.0"
    job = _wait_job(client, owner)
    assert job["status"] == "done" and job["version"] == "0.3.0"
    assert len(plugin.run.argv) == 1
    state = client.get("/system/state", headers=owner).json()
    assert state["tools"]["latest"] == "0.3.0" and state["tools"]["job"]["status"] == "done"


def test_install_fails_with_checksum_mismatch(client, owner, plugin):
    plugin.gh.sums = b"0" * 64 + b"  fogarhome-openclaw-plugin-fogar-0.3.0.tgz\n"
    client.post(INSTALL, json={"version": "0.3.0", "confirm": True}, headers=owner)
    job = _wait_job(client, owner)
    assert job["status"] == "failed" and job["reason"] == "checksum_mismatch"
    assert plugin.run.argv == []


def test_new_capabilities_are_accepted_in_a_second_call_and_audited(client, owner, plugin, db_engine):
    plugin.run.needs_consent = True
    plugin.gh.package = package(["ha_act"])
    body = {"version": "0.3.0", "confirm": True}
    assert client.post(INSTALL, json=body, headers=owner).status_code == 202
    job = _wait_job(client, owner)
    assert job["reason"] == "consent_required" and job["consent"] == {"tools": ["ha_act"], "other": []}
    r = client.post(INSTALL, json={**body, "accept_capabilities": "true"}, headers=owner)
    assert r.status_code == 422  # solo el booleano
    client.post(INSTALL, json={**body, "accept_capabilities": True}, headers=owner)
    assert _wait_job(client, owner)["status"] == "done"
    assert [r.target for r in _rows(db_engine)] == ["0.3.0", "0.3.0 accept_capabilities"]


def test_install_needs_confirm(client, owner, plugin, db_engine):
    for body in ({"version": "0.3.0"}, {"version": "0.3.0", "confirm": False}):
        r = client.post(INSTALL, json=body, headers=owner)
        assert r.status_code == 409 and r.json()["detail"] == {"code": "confirmation_required"}
    r = client.post(INSTALL, json={"version": "0.3.0", "confirm": "true"}, headers=owner)
    assert r.status_code == 422  # solo el booleano
    assert _rows(db_engine) == [] and plugin.gh.seen == [] and plugin.run.argv == []


@pytest.mark.parametrize("body", [
    {"version": "https://evil.example/plugin.tgz", "confirm": True},
    {"version": "/tmp/plugin.tgz", "confirm": True},
    {"version": "9.9.9", "confirm": True},
])
def test_unknown_version_is_422_and_downloads_nothing(client, owner, plugin, db_engine, body):
    r = client.post(INSTALL, json=body, headers=owner)
    assert r.status_code == 422 and r.json()["detail"] == {"code": "unknown_version"}
    assert not any("releases/download" in u for u in plugin.gh.seen)
    assert _rows(db_engine) == [] and plugin.run.argv == []


@pytest.mark.parametrize("body", [
    {"version": "0.3.0", "confirm": True, "url": "https://evil.example/plugin.tgz"},
    {"url": "https://evil.example/plugin.tgz", "confirm": True},
    {"version": 3, "confirm": True},
])
def test_strict_body(client, owner, plugin, body):
    assert client.post(INSTALL, json=body, headers=owner).status_code == 422
    assert plugin.gh.seen == [] and plugin.run.argv == []


def test_install_in_progress(client, owner, plugin):
    plugin.updates._job = {"version": "0.3.0", "status": "installing", "started_at": "x"}
    r = client.post(INSTALL, json={"version": "0.2.1", "confirm": True}, headers=owner)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "install_in_progress"}
    assert plugin.run.argv == []


def test_cannot_install_when_openclaw_is_elsewhere(client, owner, plugin):
    plugin.updates._command = lambda: (None, "remote_orchestrator")
    body = client.get("/system/orchestrator/plugin", headers=owner).json()
    assert body["can_install"] is False and body["reason"] == "remote_orchestrator"
    r = client.post(INSTALL, json={"version": "0.3.0", "confirm": True}, headers=owner)
    assert r.status_code == 503 and r.json()["detail"] == {"code": "cannot_install"}


def test_no_audit_no_install(client, owner, plugin, db_engine, monkeypatch):
    from fogar_gateway.api import system_routes

    async def broken(*args, **kwargs):
        raise AuditUnavailable

    monkeypatch.setattr(system_routes, "audit_required", broken)
    r = client.post(INSTALL, json={"version": "0.3.0", "confirm": True}, headers=owner)
    assert r.status_code == 503 and r.json()["detail"] == {"code": "audit_unavailable"}
    assert plugin.updates.summary()["job"] is None and plugin.run.argv == []
    assert not any("releases/download" in u for u in plugin.gh.seen)


def test_the_machine_can_install(client, plugin):
    r = client.post(INSTALL, json={"version": "0.3.0", "confirm": True}, headers=MACHINE)
    assert r.status_code == 202
    assert _wait_job(client, MACHINE)["status"] == "done"


@pytest.mark.parametrize("who", ["member", "household", "admin_without_home_admin"])
def test_only_admins_with_home_admin(client, plugin, who, request, db_engine):
    headers = request.getfixturevalue(who)
    assert client.get("/system/orchestrator/plugin", headers=headers).status_code == 403
    assert client.post("/system/orchestrator/plugin/check", headers=headers).status_code == 403
    r = client.post(INSTALL, json={"version": "0.3.0", "confirm": True}, headers=headers)
    assert r.status_code == 403
    assert plugin.gh.seen == [] and plugin.run.argv == []
    assert all(row.effect == "deny" for row in _rows(db_engine))


def test_state_carries_the_plugin_block_without_github(client, owner, plugin):
    tools = client.get("/system/state", headers=owner).json()["tools"]
    assert tools["latest"] is None and tools["job"] is None
    assert plugin.gh.seen == []
