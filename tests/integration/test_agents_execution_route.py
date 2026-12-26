"""`GET /system/orchestrator/agents`: solo el resultado, nunca la configuración de OpenClaw."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from tests.integration.conftest import ADMIN_TOKEN

URL = "/system/orchestrator/agents"
MACHINE = {"x-admin-token": ADMIN_TOKEN}


@pytest.fixture
def openclaw(client, monkeypatch):
    fake = client.app.state.openclaw
    monkeypatch.setattr(fake, "request", AsyncMock(return_value={"raw": "SECRETO", "config": {
        "gateway": {"auth": {"token": "SECRETO"}},
        "agents": {"entries": {"dev": {}, "tele": {"tools": {"allow": ["tv_*"]}}}},
    }}))
    monkeypatch.setattr(fake, "gateway_info", SimpleNamespace(agents=["dev", "tele"]))
    return fake


def test_says_where_each_agent_runs_and_nothing_else(client, openclaw):
    r = client.get(URL, headers=MACHINE)
    assert r.status_code == 200
    assert r.json() == {"agents": [
        {"agent": "dev", "terminal": "server", "files": "server"},
        {"agent": "tele", "terminal": "none", "files": "none"},
    ]}
    openclaw.request.assert_awaited_once_with("config.get", {})


def test_needs_a_credential(client, openclaw):
    assert client.get(URL).status_code == 401
    openclaw.request.assert_not_awaited()


@pytest.mark.parametrize(("code", "status"), [
    ("orchestrator_unavailable", 503), ("orchestrator_disconnected", 503), ("orchestrator_error", 502),
])
def test_openclaw_failures_keep_their_stable_code(client, openclaw, code, status):
    openclaw.request.side_effect = OrchestratorRequestError(code)
    r = client.get(URL, headers=MACHINE)
    assert (r.status_code, r.json()["detail"]) == (status, code)


def test_an_answer_without_config_is_an_error_not_an_empty_list(client, openclaw):
    openclaw.request.return_value = {}
    r = client.get(URL, headers=MACHINE)
    assert (r.status_code, r.json()["detail"]) == (502, "orchestrator_error")
