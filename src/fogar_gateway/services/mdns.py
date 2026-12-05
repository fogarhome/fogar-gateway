"""mdns.py
~~~~~~~
Anuncio del gateway en la red local por mDNS/DNS-SD (#472), para que Home Assistant lo descubra
por zeroconf y solo pida el código de emparejamiento.

- Tipo de servicio `_fogar-gateway._tcp.local.`; TXT `version`, `gateway_id`, `instance_id`,
  `protocol` y `https`: lo mismo que `/.well-known/fogar-gateway` más la versión del protocolo y
  si el puerto anunciado habla TLS. `gateway_id` es fijo (el `unique_id` de HA); `instance_id`
  cambia en cada arranque. Nada secreto, ni el nombre del gateway (`GATEWAY_NAME`, como en
  `/.well-known`); sí lleva el nombre del equipo (hostname), en el nombre de la instancia y en
  `fogar-<equipo>.local.`, como cualquier anuncio mDNS de la LAN.
- Solo IPv4 privadas (RFC 1918) de interfaces físicas: nunca loopback, enlace local, la tailnet
  (100.64.0.0/10 y sus interfaces) ni redes virtuales (Docker, libvirt, VPN). El zeroconf solo
  escucha y responde en esas interfaces, así que la tailnet ni oye el anuncio.
- `MDNS_ANNOUNCE`: `auto` (por defecto) anuncia salvo en Docker; `on` también en Docker (con
  `network_mode: host`); `off` nunca. Una VPS sin red privada no tiene nada que anunciar.
- Nunca tumba el arranque: el registro va en segundo plano y un fallo (sin multicast, sin
  interfaces) es un aviso en el log y `failed` en `/system/state`. Al parar se envían las
  despedidas (TTL 0) y el anuncio desaparece.

Las direcciones se leen al arrancar: si cambia la IP de la LAN, el anuncio cambia al reiniciar.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import signal
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal

from fogar_gateway.services.reconnection import describe_error, traceback_no_message
from fogar_gateway.services.teardown import Teardown

logger = logging.getLogger(__name__)

SERVICE_TYPE = "_fogar-gateway._tcp.local."
# Tope del registro (sondeo + anuncios, ~2 s en una red normal) y de la despedida al parar.
REGISTER_TIMEOUT_S = 15.0
CLOSE_TIMEOUT_S = 3.0

Mode = Literal["auto", "on", "off"]
State = Literal["off", "docker", "no_lan", "starting", "announced", "failed", "stopped"]

# Solo estas redes son «la LAN de casa». 100.64.0.0/10 (CGNAT, la tailnet), 169.254/16 y
# 127/8 quedan fuera por no estar aquí.
_LAN_NETS = tuple(
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
# Interfaces que no son la LAN aunque lleven una IP privada: loopback, la tailnet, VPN y redes
# virtuales (Docker, libvirt, VirtualBox, VMware, LXC, Kubernetes). `br0` sí puede ser la LAN
# (un puente de máquinas virtuales): solo se excluye `br-` (redes de Docker).
_VIRTUAL_PREFIXES = (
    "lo", "tailscale", "utun", "tun", "tap", "wg", "zt", "docker", "br-", "veth", "virbr",
    "vboxnet", "vmnet", "lxc", "lxd", "cni", "flannel", "cali", "kube", "podman", "awdl", "llw",
    "bridge",
)
_ALL_INTERFACES = ("", "0.0.0.0", "::")
_DNS_LABEL_MAX = 63
# El puerto de `fogar-gw serve` (cli/serve.PORT; test_mdns comprueba que coinciden).
DEFAULT_PORT = 8004


@dataclass(frozen=True)
class Listen:
    """Dónde escucha el gateway: host de escucha, puerto y si ese puerto habla TLS."""

    host: str
    port: int
    https: bool


def uvicorn_listen() -> Listen | None:
    """Host, puerto y TLS del uvicorn que sirve este proceso, o None si no se sabe.

    uvicorn no los pasa a la app (el scope de `lifespan` no lleva `server`), pero mientras sirve
    tiene puestos sus manejadores de señales, que son métodos de su `Server`: de ahí sale su
    `config`. Vale para `fogar-gw serve` (8004) y para `uvicorn --port N`; con un socket
    heredado (`--fd`) o Unix (`--uds`) no hay puerto que anunciar.
    """
    for sig in (signal.SIGTERM, signal.SIGINT):
        server = getattr(signal.getsignal(sig), "__self__", None)
        config = getattr(server, "config", None)
        if config is None:
            continue
        if getattr(config, "uds", None) or getattr(config, "fd", None) is not None:
            return None
        host, port = getattr(config, "host", None), getattr(config, "port", None)
        if isinstance(host, str) and isinstance(port, int) and port > 0:
            return Listen(host, port, bool(getattr(config, "is_ssl", False)))
    return None


def _is_virtual(adapter_name: str) -> bool:
    return adapter_name.lower().startswith(_VIRTUAL_PREFIXES)


def is_lan_ipv4(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return addr.version == 4 and any(addr in net for net in _LAN_NETS)


def lan_addresses(adapters: Iterable[Any], preferred: str | None = None) -> list[str]:
    """IPv4 de la LAN de las interfaces físicas (objetos de `ifaddr.get_adapters()`), sin
    repetir; `preferred` (la IP de la ruta por defecto) primero, que es la que HA toma como
    `host`."""
    found: list[str] = []
    for adapter in adapters:
        if _is_virtual(str(getattr(adapter, "name", ""))):
            continue
        for ip in getattr(adapter, "ips", ()):
            value = getattr(ip, "ip", None)
            if isinstance(value, str) and is_lan_ipv4(value) and value not in found:
                found.append(value)
    if preferred in found:
        found.remove(preferred)
        found.insert(0, preferred)
    return found


def select_addresses(bind: str, adapters: Iterable[Any], preferred: str | None = None) -> list[str]:
    """Qué IPv4 se anuncian según dónde escucha el gateway.

    En todas las interfaces, las de la LAN; en una IP concreta, esa si es de la LAN (escuchando
    solo en loopback o en la tailnet no hay nada que anunciar en la LAN).
    """
    if bind in _ALL_INTERFACES:
        return lan_addresses(adapters, preferred)
    host = bind.strip("[]")
    return [host] if is_lan_ipv4(host) else []


def build_txt(
    *, version: str, gateway_id: str, instance_id: str, protocol: int, https: bool
) -> dict[str, str]:
    """El TXT del anuncio: lo de `/.well-known/fogar-gateway` más `protocol` y `https`."""
    return {
        "version": version,
        "gateway_id": gateway_id,
        "instance_id": instance_id,
        "protocol": str(protocol),
        "https": "1" if https else "0",
    }


def _clip_utf8(text: str, limit: int) -> str:
    raw = text.encode("utf-8")[:limit]
    return raw.decode("utf-8", errors="ignore")


def instance_name(hostname: str, port: int = DEFAULT_PORT) -> str:
    """Nombre de la instancia: «Fogar Gateway (equipo)», con el puerto si no es el 8004
    («Fogar Gateway (equipo, 8024)»), ≤ 63 bytes.

    El puerto distingue dos gateways del mismo equipo (producción y desarrollo): entre procesos
    de un mismo equipo el sondeo de zeroconf no ve el choque (la respuesta unicast al 5353 se la
    lleva otro socket). Entre equipos sí lo ve, y renombra («…-2»).
    """
    host = hostname.split(".", 1)[0].strip() or "gateway"
    prefix, suffix = "Fogar Gateway (", ")" if port == DEFAULT_PORT else f", {port})"
    room = _DNS_LABEL_MAX - len((prefix + suffix).encode("utf-8"))
    return f"{prefix}{_clip_utf8(host, room)}{suffix}"


def server_name(hostname: str) -> str:
    """El nombre de host propio del anuncio (`fogar-<equipo>.local.`): no el del equipo, que ya
    anuncia avahi con sus direcciones (Docker incluido) y chocaría con las nuestras."""
    host = re.sub(r"[^a-z0-9-]+", "-", hostname.split(".", 1)[0].lower()).strip("-") or "gateway"
    return f"fogar-{host[: _DNS_LABEL_MAX - len('fogar-')]}.local."


class MdnsAnnouncer:
    """El anuncio de este gateway (`app.state.mdns`). `start` decide y lanza el registro en
    segundo plano; `aclose` lo retira. Nunca lanza `Exception` hacia el lifespan."""

    def __init__(
        self,
        *,
        mode: Mode,
        in_docker: bool,
        listen: Listen,
        addresses: Callable[[str], list[str]],
        txt: dict[str, str],
        hostname: str,
        zeroconf_factory: Callable[[list[str]], Any] | None = None,
    ) -> None:
        self._mode = mode
        self._in_docker = in_docker
        self._listen = listen
        self._addresses = addresses
        self._txt = txt
        self._hostname = hostname
        self._factory = zeroconf_factory or _async_zeroconf
        self._task: asyncio.Task[None] | None = None
        self._zc: Any = None
        self.state: State = "off"
        self.name: str | None = None
        self.addresses: list[str] = []
        self.error: str | None = None

    def start(self) -> None:
        """Decide si se anuncia y, si sí, registra en segundo plano (el sondeo tarda ~2 s)."""
        if self._mode == "off":
            self.state = "off"
            logger.info("mDNS: anuncio apagado (MDNS_ANNOUNCE=off)")
            return
        if self._mode == "auto" and self._in_docker:
            self.state = "docker"
            logger.info("mDNS: sin anuncio en Docker (MDNS_ANNOUNCE=on si usa la red del host)")
            return
        try:
            self.addresses = self._addresses(self._listen.host)
        except Exception as e:  # noqa: BLE001 — frontera: el anuncio nunca tumba el arranque (#472)
            self._fail(e, "al leer las interfaces")
            return
        if not self.addresses:
            self.state = "no_lan"
            logger.info("mDNS: sin anuncio, el gateway no escucha en una IP de red local")
            return
        self.state = "starting"
        self._task = asyncio.create_task(self._register(), name="mdns-register")

    async def _register(self) -> None:
        from zeroconf import ServiceInfo

        name = instance_name(self._hostname, self._listen.port)
        info = ServiceInfo(
            SERVICE_TYPE,
            f"{name}.{SERVICE_TYPE}",
            port=self._listen.port,
            properties=self._txt,
            server=server_name(self._hostname),
            parsed_addresses=self.addresses,
        )
        try:
            self._zc = self._factory(self.addresses)
            async with asyncio.timeout(REGISTER_TIMEOUT_S):
                announced = await self._zc.async_register_service(info, allow_name_change=True)
                await announced
        except Exception as e:  # noqa: BLE001 — frontera: el anuncio nunca tumba el gateway (#472)
            self._fail(e, "al registrar")
            await self._close_zeroconf()
            return
        # allow_name_change: si el nombre estaba cogido en la red, info.name ya lleva «-2».
        self.name = info.name.removesuffix(f".{SERVICE_TYPE}")
        self.state = "announced"
        logger.info(
            "mDNS: anunciado %s como «%s» en %s puerto %d",
            SERVICE_TYPE, self.name, ", ".join(self.addresses), self._listen.port,
        )

    def _fail(self, e: BaseException, when: str) -> None:
        self.state = "failed"
        self.error = describe_error(e)
        logger.warning("mDNS: el gateway sigue sin anunciarse; falló %s (%s)", when, self.error)
        logger.debug("mDNS: %s", traceback_no_message(e))

    async def _close_zeroconf(self) -> None:
        zc, self._zc = self._zc, None
        if zc is None:
            return
        try:
            async with asyncio.timeout(CLOSE_TIMEOUT_S):
                await zc.async_close()  # despedidas (TTL 0) de lo registrado y cierra los sockets
        except Exception as e:  # noqa: BLE001 — frontera: cerrar el anuncio no tumba el apagado
            logger.debug("mDNS: cierre con error (%s)", describe_error(e))

    async def aclose(self) -> None:
        """Retira el anuncio: corta un registro a medias y envía las despedidas."""
        task, self._task = self._task, None
        was_announced = self.state == "announced"
        async with Teardown("mDNS") as td:
            await td.cancel(task, "registro del anuncio mDNS")
            await td.step(self._close_zeroconf(), "retirada del anuncio mDNS")
        if self.state in ("starting", "announced"):
            self.state = "stopped"
        if was_announced:
            logger.info("mDNS: anuncio retirado")

    def snapshot(self) -> dict[str, Any]:
        """El bloque `mdns` de `/system/state`. Sin nada secreto: lo mismo que oye la LAN."""
        return {
            "state": self.state,
            "service_type": SERVICE_TYPE,
            "name": self.name,
            "addresses": list(self.addresses) if self.state == "announced" else [],
            "port": self._listen.port,
            "https": self._listen.https,
            "error": self.error,
        }


def _async_zeroconf(addresses: list[str]) -> Any:
    """Un zeroconf solo IPv4 y solo en las interfaces de esas IPs: la tailnet no lo oye."""
    from zeroconf import IPVersion
    from zeroconf.asyncio import AsyncZeroconf

    return AsyncZeroconf(interfaces=list(addresses), ip_version=IPVersion.V4Only)
