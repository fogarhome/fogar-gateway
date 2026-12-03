"""GET /system/access: las vías para llegar al gateway, con caché de 15 s."""

import pytest

from fogar_gateway import access as access_mod
from fogar_gateway.api import pairing_routes, system_routes
from fogar_gateway.services import mdns

ROUTE = access_mod.Route("lan", "http://192.168.1.5:8004", False, "sin_verificar", "", True)


@pytest.fixture()
def calls(monkeypatch):
    system_routes._access_cache = None
    seen: list[tuple] = []

    def fake(*args, **kwargs):
        seen.append(args)
        return [ROUTE]

    monkeypatch.setattr(access_mod, "collect", fake)
    yield seen
    system_routes._access_cache = None


def test_admin_access_requires_token(client):
    assert client.get("/system/access", headers={"x-admin-token": "wrong"}).status_code == 401


def test_admin_access_lists_routes(client, admin_headers, calls):
    r = client.get("/system/access", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["docker"], bool)
    assert body["routes"] == [ROUTE.as_dict()] and body["routes"][0]["recommended"] is True


def test_admin_access_cached(client, admin_headers, calls):
    client.get("/system/access", headers=admin_headers)
    client.get("/system/access", headers=admin_headers)
    assert len(calls) == 1


def test_admin_access_passes_instance_id(client, admin_headers, calls):
    client.get("/system/access", headers=admin_headers)
    assert calls[0][3] == pairing_routes.INSTANCE_ID


def test_admin_access_uses_the_listening_port(client, admin_headers, calls, monkeypatch):
    monkeypatch.setattr(mdns, "uvicorn_listen", lambda: mdns.Listen("0.0.0.0", 8024, False))
    client.get("/system/access", headers=admin_headers)
    assert calls[0][1] == 8024


def test_admin_access_falls_back_to_8004(client, admin_headers, calls, monkeypatch):
    monkeypatch.setattr(mdns, "uvicorn_listen", lambda: None)
    client.get("/system/access", headers=admin_headers)
    assert calls[0][1] == 8004


def test_admin_access_says_the_gateway_is_listening(client, admin_headers, monkeypatch):
    # quien responde es este proceso: un serve nuestro en su puerto no es conflicto (5.2.1)
    system_routes._access_cache = None
    got: dict = {}
    monkeypatch.setattr(access_mod, "collect", lambda *a, **k: got.update(k) or [ROUTE])
    client.get("/system/access", headers=admin_headers)
    system_routes._access_cache = None
    assert got["listening"] is True
