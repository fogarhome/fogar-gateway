"""OpenClaw y el TTS y el STT locales no pasan por el proxy del entorno: con `http_proxy` puesto, ese
proxy no ve ni la conexión ni el secreto. Proxy falso en el loopback; tokens falsos."""

import asyncio
import base64
import hashlib
import re

import pytest

TOKEN = "TOKEN-FALSO-PROXY-fedcba9876543210"


class _Proxy:
    """Proxy HTTP falso en el loopback que hace de túnel y de extremo: acepta CONNECT, completa el
    upgrade, opcionalmente manda el `connect.challenge` de OpenClaw (sin nonce) y lee el primer
    frame del cliente, quitándole la máscara (lo que vería quien opera el proxy en un ws:// en
    claro)."""

    def __init__(self, challenge: bool = False) -> None:
        self.challenge = challenge
        self.seen = bytearray()
        self.server = None

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self.server.close()
        await self.server.wait_closed()

    async def _handle(self, reader, writer) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            self.seen += head
            if not head.startswith(b"CONNECT"):
                writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            req = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            self.seen += req
            key = re.search(rb"(?i)sec-websocket-key:\s*(\S+)", req).group(1)
            accept = base64.b64encode(
                hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()
            )
            writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                         b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            if self.challenge:
                msg = b'{"type":"event","event":"connect.challenge","payload":{}}'
                writer.write(bytes([0x81, len(msg)]) + msg)
            await writer.drain()
            _, b1 = await asyncio.wait_for(reader.readexactly(2), 5)
            n = b1 & 0x7F
            if n == 126:
                n = int.from_bytes(await reader.readexactly(2), "big")
            elif n == 127:
                n = int.from_bytes(await reader.readexactly(8), "big")
            mask = await reader.readexactly(4) if b1 & 0x80 else b"\0\0\0\0"
            data = await asyncio.wait_for(reader.readexactly(n), 5)
            self.seen += bytes(c ^ mask[i % 4] for i, c in enumerate(data))
        except Exception:  # el proxy falso nunca rompe el test
            pass
        finally:
            writer.close()


@pytest.fixture
def env_proxy(monkeypatch):
    for name in ("no_proxy", "NO_PROXY", "all_proxy", "ALL_PROXY", "https_proxy", "HTTPS_PROXY",
                 "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    return lambda port: monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{port}")


async def _through(proxy: _Proxy, coro_factory, env_proxy) -> str:
    env_proxy(await proxy.start())
    try:
        async with asyncio.timeout(15):
            await coro_factory()
    except BaseException as e:  # sin servicio real falla; importa por dónde fue
        if isinstance(e, KeyboardInterrupt):
            raise
    finally:
        await proxy.stop()
    return bytes(proxy.seen).decode(errors="replace")


async def test_cliente_openclaw_debe_no_mandar_el_token_de_operador_al_proxy_del_entorno(env_proxy):
    """Atacante: quien opera (o escucha el camino hasta) el proxy HTTP del entorno del gateway o de
    `fogar-gw onboard`. Barrera: la conexión con OpenClaw en loopback no tiene intermediarios
    (verify.py:75 lo pretende). Daño: el token de operador de OpenClaw viaja en claro por el proxy."""
    from fogar_gateway.services.channel import ChannelHub
    from fogar_gateway.services.openclaw.client import OpenClawClient
    from fogar_gateway.services.openclaw.dispatcher import FrameDispatcher
    from fogar_gateway.services.openclaw.registry import TurnRegistry

    reg = TurnRegistry()
    client = OpenClawClient(host="127.0.0.1", port=9, token=TOKEN, turn_registry=reg,
                            dispatcher=FrameDispatcher(reg, ChannelHub(turn_registry=reg)),
                            use_device_token=False)

    async def go():
        try:
            await client.connect()
        finally:
            try:
                await client.close()
            except Exception:
                pass

    seen = await _through(_Proxy(challenge=True), go, env_proxy)
    assert TOKEN not in seen and not seen, (
        f"OpenClawClient fue por el proxy del entorno y le mandó el token de operador: "
        f"{seen[:120]!r} ... token visto={TOKEN in seen}"
    )


async def test_cliente_tts_debe_no_mandar_su_clave_al_proxy_del_entorno(env_proxy):
    """Atacante: quien opera el proxy HTTP del entorno. Barrera: la clave del TTS local solo viaja
    por loopback. Daño: el frame `auth` con la clave llega en claro al proxy."""
    from fogar_gateway.services.tts_client import TTSClient

    client = TTSClient("127.0.0.1:9", TOKEN, "v-variantes")

    async def go():
        try:
            await client.connect()
        finally:
            await client.close()

    seen = await _through(_Proxy(), go, env_proxy)
    assert TOKEN not in seen and not seen, (
        f"TTSClient fue por el proxy del entorno: {seen[:80]!r} ... token visto={TOKEN in seen}"
    )


async def test_cliente_stt_debe_no_mandar_su_clave_al_proxy_del_entorno(env_proxy):
    """Atacante: quien opera el proxy HTTP del entorno. Barrera: la clave del transcriptor local solo
    viaja por loopback. Daño: el frame `start` con la clave llega en claro al proxy."""
    from fogar_gateway.services.transcriber_client import TranscriberClient

    client = TranscriberClient("127.0.0.1:9", "v-variantes")

    async def go():
        try:
            await client.connect(token=TOKEN)
        finally:
            await client.close()

    seen = await _through(_Proxy(), go, env_proxy)
    assert TOKEN not in seen and not seen, (
        f"TranscriberClient fue por el proxy del entorno: {seen[:80]!r} ... token visto={TOKEN in seen}"
    )
