"""Anuncio mDNS del gateway (#472): TXT, interfaces, ajuste, fallos y retirada."""

import asyncio
import logging
import signal
from types import SimpleNamespace

import pytest

from fogar_gateway.services import mdns
from fogar_gateway.services.mdns import (
    SERVICE_TYPE,
    Listen,
    MdnsAnnouncer,
    build_txt,
    instance_name,
    lan_addresses,
    select_addresses,
    server_name,
    uvicorn_listen,
)


def adapter(name: str, *ips: str) -> SimpleNamespace:
    return SimpleNamespace(name=name, ips=[SimpleNamespace(ip=ip) for ip in ips])


# Un servidor de casa típico: LAN por cable y wifi, Tailscale, Docker y una VM.
ADAPTERS = [
    adapter("lo", "127.0.0.1", ("::1", 0, 0)),
    adapter("eth0", "192.168.1.5", ("fe80::1", 0, 2), "169.254.3.4"),
    adapter("wlan0", "10.0.0.7"),
    adapter("tailscale0", "100.101.102.103", ("fd7a:115c:a1e0::1", 0, 0)),
    adapter("docker0", "172.17.0.1"),
    adapter("br-1a2b3c", "172.18.0.1"),
    adapter("veth9f", "172.17.0.2"),
    adapter("virbr0", "192.168.122.1"),
    adapter("wg0", "10.8.0.1"),
    adapter("enp3s0", "203.0.113.9"),  # pública (VPS)
]


# ---------------------------------------------------------------------------
# TXT y nombres
# ---------------------------------------------------------------------------


def test_txt_has_well_known_fields_protocol_and_https():
    txt = build_txt(version="5.2.0", gateway_id="0b6f3e52-1c4d-4f7a-9a2e-5d8c7b6a4f31",
                    instance_id="3f9a1c2e7b5d4a60", protocol=5, https=False)
    assert txt == {"version": "5.2.0", "gateway_id": "0b6f3e52-1c4d-4f7a-9a2e-5d8c7b6a4f31",
                   "instance_id": "3f9a1c2e7b5d4a60", "protocol": "5", "https": "0"}
    assert build_txt(
        version="5.2.0", gateway_id="g", instance_id="x", protocol=5, https=True
    )["https"] == "1"


def test_txt_carries_nothing_secret_or_personal(monkeypatch):
    from fogar_gateway.core.config import settings

    monkeypatch.setattr(settings, "GATEWAY_NAME", "Casa de Sito")
    monkeypatch.setattr(settings, "ADMIN_TOKEN", "admin-secret-123")
    txt = build_txt(version="5.2.0", gateway_id="g", instance_id="x", protocol=5, https=False)
    assert set(txt) == {"version", "gateway_id", "instance_id", "protocol", "https"}
    assert not any("Sito" in v or "secret" in v for v in txt.values())


def test_service_type_is_valid_dns_sd():
    from zeroconf import ServiceInfo

    # python-zeroconf valida el tipo (nombre de servicio ≤ 15 caracteres, _tcp) al construir.
    info = ServiceInfo(SERVICE_TYPE, f"x.{SERVICE_TYPE}", port=8004, parsed_addresses=["10.0.0.1"])
    assert info.type == "_fogar-gateway._tcp.local."


def test_instance_and_server_names():
    assert instance_name("green-house") == "Fogar Gateway (green-house)"
    assert instance_name("green-house.lan") == "Fogar Gateway (green-house)"
    assert instance_name("") == "Fogar Gateway (gateway)"
    assert len(instance_name("ñ" * 80).encode()) <= 63
    # Otro puerto (desarrollo en el mismo equipo): el nombre lo lleva y no choca.
    assert instance_name("green-house", 8024) == "Fogar Gateway (green-house, 8024)"
    assert instance_name("green-house", 8004) == "Fogar Gateway (green-house)"
    assert len(instance_name("ñ" * 80, 65535).encode()) <= 63
    assert instance_name("a" * 80, 65535).endswith(", 65535)")


def test_default_port_is_the_one_of_fogar_gw_serve():
    from fogar_gateway.cli.serve import PORT

    assert mdns.DEFAULT_PORT == PORT
    assert server_name("Green_House.lan") == "fogar-green-house.local."
    assert server_name("") == "fogar-gateway.local."
    assert len(server_name("a" * 100).removesuffix(".local.")) <= 63


# ---------------------------------------------------------------------------
# Interfaces
# ---------------------------------------------------------------------------


def test_lan_addresses_keep_only_private_ipv4_of_physical_interfaces():
    assert lan_addresses(ADAPTERS) == ["192.168.1.5", "10.0.0.7"]


def test_lan_addresses_put_the_default_route_first():
    assert lan_addresses(ADAPTERS, preferred="10.0.0.7") == ["10.0.0.7", "192.168.1.5"]
    # Una preferida que no es de la LAN (o no está) no se cuela.
    assert lan_addresses(ADAPTERS, preferred="100.101.102.103") == ["192.168.1.5", "10.0.0.7"]


def test_lan_bridge_br0_counts_as_lan():
    assert lan_addresses([adapter("br0", "192.168.1.20")]) == ["192.168.1.20"]


def test_vps_with_public_ip_only_has_nothing_to_announce():
    assert lan_addresses([adapter("lo", "127.0.0.1"), adapter("eth0", "203.0.113.9"),
                          adapter("tailscale0", "100.64.0.1")]) == []


@pytest.mark.parametrize("bind", ["0.0.0.0", "", "::"])
def test_select_all_interfaces(bind):
    assert select_addresses(bind, ADAPTERS, "192.168.1.5") == ["192.168.1.5", "10.0.0.7"]


@pytest.mark.parametrize("bind", ["127.0.0.1", "::1", "localhost", "100.101.102.103", "203.0.113.9"])
def test_select_nothing_when_listening_off_the_lan(bind):
    assert select_addresses(bind, ADAPTERS, "192.168.1.5") == []


def test_select_specific_lan_ip_only_that():
    assert select_addresses("10.0.0.7", ADAPTERS, "192.168.1.5") == ["10.0.0.7"]


# ---------------------------------------------------------------------------
# Puerto y TLS del uvicorn que sirve
# ---------------------------------------------------------------------------


class _FakeServer:
    def __init__(self, **config):
        base = {"host": "0.0.0.0", "port": 8024, "is_ssl": False, "uds": None, "fd": None}
        self.config = SimpleNamespace(**{**base, **config})

    def handle_exit(self, sig, frame):  # pragma: no cover - nunca se llama
        pass


@pytest.fixture
def uvicorn_signals(monkeypatch):
    def install(server):
        monkeypatch.setattr(mdns.signal, "getsignal",
                            lambda sig: server.handle_exit if sig == signal.SIGTERM else None)
    return install


def test_uvicorn_listen_reads_the_serving_config(uvicorn_signals):
    uvicorn_signals(_FakeServer(port=8024))
    assert uvicorn_listen() == Listen("0.0.0.0", 8024, False)
    uvicorn_signals(_FakeServer(host="192.168.1.5", port=8443, is_ssl=True))
    assert uvicorn_listen() == Listen("192.168.1.5", 8443, True)


def test_uvicorn_listen_unknown_without_uvicorn_or_port(uvicorn_signals, monkeypatch):
    monkeypatch.setattr(mdns.signal, "getsignal", lambda sig: signal.SIG_DFL)
    assert uvicorn_listen() is None
    uvicorn_signals(_FakeServer(uds="/run/fogar.sock"))
    assert uvicorn_listen() is None
    uvicorn_signals(_FakeServer(fd=3))
    assert uvicorn_listen() is None
    uvicorn_signals(_FakeServer(port=0))
    assert uvicorn_listen() is None


# ---------------------------------------------------------------------------
# El anunciador
# ---------------------------------------------------------------------------


class FakeZeroconf:
    """Lo que el anunciador usa de AsyncZeroconf."""

    def __init__(self, interfaces, *, fail_register=None, hang=False, rename=False):
        self.interfaces = interfaces
        self.fail_register = fail_register
        self.hang = hang
        self.rename = rename
        self.registered = []
        self.closed = False

    async def async_register_service(self, info, allow_name_change=False):
        assert allow_name_change is True
        if self.fail_register:
            raise self.fail_register
        if self.hang:
            await asyncio.Event().wait()
        if self.rename:
            info.name = info.name.replace(")", ")-2", 1)  # como zeroconf al renombrar
        self.registered.append(info)

        async def announced():
            return None

        return announced()

    async def async_close(self):
        self.closed = True
        self.registered.clear()


def make(mode="auto", *, in_docker=False, addresses=("192.168.1.5",), factory=None,
         listen=Listen("0.0.0.0", 8004, False)):
    made = []

    def default_factory(ips):
        zc = FakeZeroconf(ips)
        made.append(zc)
        return zc

    ann = MdnsAnnouncer(
        mode=mode, in_docker=in_docker, listen=listen,
        addresses=lambda bind: list(addresses),
        txt=build_txt(
            version="5.2.0", gateway_id="g", instance_id="abc", protocol=5, https=listen.https
        ),
        hostname="green-house", zeroconf_factory=factory or default_factory,
    )
    return ann, made


async def _settle(ann):
    if ann._task is not None:
        await ann._task


async def test_announces_with_type_port_txt_and_only_lan_interfaces():
    ann, made = make()
    ann.start()
    assert ann.state == "starting"
    await _settle(ann)
    assert ann.name == "Fogar Gateway (green-house)"
    assert ann.state == "announced"
    (zc,) = made
    assert zc.interfaces == ["192.168.1.5"]  # el zeroconf solo escucha en la LAN
    (info,) = zc.registered
    assert info.type == SERVICE_TYPE
    assert info.name == f"Fogar Gateway (green-house).{SERVICE_TYPE}"
    assert info.server == "fogar-green-house.local."
    assert info.port == 8004
    assert info.parsed_addresses() == ["192.168.1.5"]
    assert info.decoded_properties == {"version": "5.2.0", "gateway_id": "g", "instance_id": "abc",
                                       "protocol": "5", "https": "0"}
    snap = ann.snapshot()
    assert snap == {"state": "announced", "service_type": SERVICE_TYPE,
                    "name": "Fogar Gateway (green-house)", "addresses": ["192.168.1.5"],
                    "port": 8004, "https": False, "error": None}
    await ann.aclose()


async def test_name_taken_on_the_network_gets_renamed():
    made = []

    def factory(ips):
        made.append(FakeZeroconf(ips, rename=True))
        return made[-1]

    ann, _ = make(factory=factory)
    ann.start()
    await _settle(ann)
    assert ann.snapshot()["name"] == "Fogar Gateway (green-house)-2"
    await ann.aclose()


async def test_close_withdraws_the_announcement(caplog):
    ann, made = make()
    ann.start()
    await _settle(ann)
    with caplog.at_level(logging.INFO, logger="fogar_gateway.services.mdns"):
        await ann.aclose()
    assert made[0].closed and made[0].registered == []
    assert ann.state == "stopped"
    assert ann.snapshot()["addresses"] == []
    assert "anuncio retirado" in caplog.text


async def test_close_during_registration_cancels_and_closes():
    made = []

    def factory(ips):
        made.append(FakeZeroconf(ips, hang=True))
        return made[-1]

    ann, _ = make(factory=factory)
    ann.start()
    await asyncio.sleep(0)  # el registro queda colgado en el sondeo
    await asyncio.wait_for(ann.aclose(), 2)
    assert made[0].closed
    assert ann.state == "stopped"


@pytest.mark.parametrize(("mode", "docker", "state"), [
    ("off", False, "off"),
    ("off", True, "off"),
    ("auto", True, "docker"),
])
async def test_disabled_by_config_or_docker_never_touches_the_network(mode, docker, state):
    def factory(ips):
        raise AssertionError("no debía crear zeroconf")

    ann, _ = make(mode, in_docker=docker, factory=factory)
    ann.start()
    assert ann.state == state and ann._task is None
    assert ann.snapshot()["addresses"] == []
    await ann.aclose()
    assert ann.state == state


async def test_on_announces_even_in_docker():
    ann, made = make("on", in_docker=True)
    ann.start()
    await _settle(ann)
    assert ann.state == "announced" and made
    await ann.aclose()


async def test_no_lan_address_means_no_announcement():
    ann, made = make(addresses=())
    ann.start()
    assert ann.state == "no_lan" and ann._task is None and made == []
    await ann.aclose()


async def test_zeroconf_failure_is_a_warning_not_a_crash(caplog):
    def factory(ips):
        raise OSError(19, "No such device: multicast")

    ann, _ = make(factory=factory)
    with caplog.at_level(logging.WARNING, logger="fogar_gateway.services.mdns"):
        ann.start()
        await _settle(ann)
    assert ann.state == "failed"
    assert ann.snapshot()["error"] == "OSError"
    assert "sigue sin anunciarse" in caplog.text
    assert "multicast" not in caplog.text  # el tipo, nunca el texto de la excepción
    await ann.aclose()


async def test_register_failure_closes_zeroconf():
    made = []

    def factory(ips):
        made.append(FakeZeroconf(ips, fail_register=RuntimeError("boom")))
        return made[-1]

    ann, _ = make(factory=factory)
    ann.start()
    await _settle(ann)
    assert ann.state == "failed" and ann.error == "RuntimeError"
    assert made[0].closed


async def test_register_timeout_is_a_failure(monkeypatch):
    monkeypatch.setattr(mdns, "REGISTER_TIMEOUT_S", 0.05)
    made = []

    def factory(ips):
        made.append(FakeZeroconf(ips, hang=True))
        return made[-1]

    ann, _ = make(factory=factory)
    ann.start()
    await _settle(ann)
    assert ann.state == "failed" and ann.error == "TimeoutError"
    assert made[0].closed


async def test_reading_interfaces_failure_is_a_warning():
    ann = MdnsAnnouncer(
        mode="auto", in_docker=False, listen=Listen("0.0.0.0", 8004, False),
        addresses=lambda bind: (_ for _ in ()).throw(OSError("ifaddr")),
        txt={}, hostname="h", zeroconf_factory=lambda ips: pytest.fail("sin zeroconf"),
    )
    ann.start()
    assert ann.state == "failed" and ann.error == "OSError"
    await ann.aclose()


async def test_close_timeout_does_not_hang_shutdown(monkeypatch):
    monkeypatch.setattr(mdns, "CLOSE_TIMEOUT_S", 0.05)

    class Stuck(FakeZeroconf):
        async def async_close(self):
            await asyncio.Event().wait()

    ann, _ = make(factory=lambda ips: Stuck(ips))
    ann.start()
    await _settle(ann)
    await asyncio.wait_for(ann.aclose(), 2)
    assert ann.state == "stopped"


async def test_other_port_goes_into_the_name():
    ann, made = make(listen=Listen("0.0.0.0", 8024, False))
    ann.start()
    await _settle(ann)
    (info,) = made[0].registered
    assert info.name == f"Fogar Gateway (green-house, 8024).{SERVICE_TYPE}"
    assert info.port == 8024
    await ann.aclose()
