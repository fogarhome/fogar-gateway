"""Integration tests for /system/services/orchestrator and /system/services/orchestrator/reconnect."""

from fogar_gateway.services.reconnection import ConnectionState, ServiceStatus


def test_get_orchestrator_status_connected(client, admin_headers):
    response = client.get("/system/services/orchestrator", headers=admin_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "openclaw"
    assert data["state"] == "CONNECTED"
    assert data["reconnect_attempts"] == 0
    assert data["last_error"] is None


def test_old_named_routes_are_gone(client, admin_headers):
    r = client.get("/admin/orchestrators/openclaw/status", headers=admin_headers)
    assert r.status_code == 404
    r = client.post("/admin/orchestrators/openclaw/reconnect", headers=admin_headers)
    assert r.status_code in (404, 405)


def test_get_orchestrator_status_requires_admin_token(client):
    response = client.get("/system/services/orchestrator")
    assert response.status_code == 401


def _disconnected(mock_registry) -> None:
    mock_registry.status.return_value = ServiceStatus(
        name="openclaw", state=ConnectionState.RECONNECTING, connected_at=None,
        reconnect_attempts=1, last_error=None,
    )


def test_post_orchestrator_reconnect_accepted(client, admin_headers, mock_registry):
    _disconnected(mock_registry)
    response = client.post("/system/services/orchestrator/reconnect", headers=admin_headers)
    assert response.status_code == 202


def test_post_orchestrator_reconnect_triggers_without_blocking_connect(
    client, admin_headers, mock_registry
):
    """Issue #103: the endpoint must call trigger_reconnect() (the loop retries now) and
    not the blocking connect() directly. #272: no job id any more."""
    _disconnected(mock_registry)
    connect_calls_before = mock_registry.connect.call_count

    response = client.post("/system/services/orchestrator/reconnect", headers=admin_headers)

    assert response.status_code == 202
    assert response.json() == {"accepted": True}
    mock_registry.trigger_reconnect.assert_called_once()
    assert mock_registry.connect.call_count == connect_calls_before


def test_post_orchestrator_reconnect_not_accepted_when_connected(
    client, admin_headers, mock_registry
):
    """Already CONNECTED: reconnecting would tear down a healthy socket (and nothing is triggered)."""

    response = client.post("/system/services/orchestrator/reconnect", headers=admin_headers)

    assert response.status_code == 202
    assert response.json() == {"accepted": False}
    mock_registry.trigger_reconnect.assert_not_called()
