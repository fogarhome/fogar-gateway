"""El anuncio mDNS en el ciclo de vida del gateway (#472): arranca con él, un fallo de zeroconf
no tumba el arranque y al parar se retira."""

import pytest

from fogar_gateway.main import app
from fogar_gateway.services import mdns
from tests.unit.test_mdns import FakeZeroconf


@pytest.fixture
def zeroconfs(monkeypatch):
    """MDNS_ANNOUNCE=on con una IP de LAN de mentira y un zeroconf falso (nada sale a la red)."""
    from fogar_gateway.core.config import settings

    made: list[FakeZeroconf] = []

    def factory(ips):
        made.append(FakeZeroconf(ips))
        return made[-1]

    monkeypatch.setattr(settings, "MDNS_ANNOUNCE", "on")
    monkeypatch.setattr("fogar_gateway.main.select_addresses", lambda bind, *a: ["192.168.1.5"])
    monkeypatch.setattr(mdns, "_async_zeroconf", factory)
    return made


@pytest.fixture
def broken_zeroconf(monkeypatch):
    from fogar_gateway.core.config import settings

    def factory(ips):
        raise OSError("sin multicast")

    monkeypatch.setattr(settings, "MDNS_ANNOUNCE", "on")
    monkeypatch.setattr("fogar_gateway.main.select_addresses", lambda bind, *a: ["192.168.1.5"])
    monkeypatch.setattr(mdns, "_async_zeroconf", factory)


def _wait_state(client, headers, want):
    import time

    deadline = time.monotonic() + 5
    while True:
        block = client.get("/system/state", headers=headers).json()["mdns"]
        if block["state"] == want or time.monotonic() > deadline:
            return block
        time.sleep(0.02)


def test_gateway_announces_while_running_and_withdraws_on_shutdown(zeroconfs, client, admin_headers):
    from fogar_gateway.api.pairing_routes import INSTANCE_ID

    block = _wait_state(client, admin_headers, "announced")
    assert block["state"] == "announced"
    assert block["addresses"] == ["192.168.1.5"]
    # Sin uvicorn delante (TestClient), el puerto es el de `fogar-gw serve`.
    assert block["port"] == 8004 and block["https"] is False
    (zc,) = zeroconfs
    (info,) = zc.registered
    well_known = client.get("/.well-known/fogar-gateway").json()
    assert info.decoded_properties["instance_id"] == INSTANCE_ID == well_known["instance_id"]
    # El identificador fijo (#472): el mismo en el TXT y en /.well-known.
    assert info.decoded_properties["gateway_id"] == well_known["gateway_id"]
    client.__exit__(None, None, None)  # parada del gateway: lifespan shutdown
    assert zc.closed and zc.registered == []
    assert app.state.mdns.state == "stopped"


def test_gateway_starts_even_if_zeroconf_fails(broken_zeroconf, client, admin_headers):
    block = _wait_state(client, admin_headers, "failed")
    assert block["state"] == "failed" and block["error"] == "OSError"
    assert client.get("/healthz").status_code == 200
