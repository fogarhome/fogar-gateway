"""Scriptable fogar-transcriber (protocol 2) on 127.0.0.1, port 0.

The handshake follows the real server (`clients/API_GUIDE.md`, StreamingSession.h at
v5.1.0): `start` with `protocol: 2` -> `ready {protocol: 2}`; a wrong token -> `error
AUTH_FAILED` and close 1008. After `ready` the test drives each connection by hand:
`conn = await fake.next_conn()`, `await conn.send({...})`, `await conn.wait_for(pred)`.
"""

from __future__ import annotations

import asyncio
import json

import websockets


class Conn:
    def __init__(self, ws, start: dict) -> None:
        self.ws = ws
        self.start = start
        self.received: list[bytes | dict] = []  # audio frames and JSON messages, in order
        self._changed = asyncio.Event()

    @property
    def commits(self) -> int:
        return sum(1 for m in self.received if isinstance(m, dict) and m.get("type") == "commit")

    @property
    def frames(self) -> int:
        return sum(1 for m in self.received if isinstance(m, bytes))

    async def send(self, msg: dict) -> None:
        await self.ws.send(json.dumps(msg))

    async def final(self, utterance: int, text: str, **extra) -> None:
        await self.send({"type": "final", "utterance": utterance, "text": text, "complete": True} | extra)

    async def close(self, code: int = 1000) -> None:
        await self.ws.close(code)

    async def wait_for(self, pred, timeout: float = 3.0) -> None:
        async with asyncio.timeout(timeout):
            while not pred(self):
                self._changed.clear()
                await self._changed.wait()


class FakeTranscriberV2:
    def __init__(
        self, token: str | None = None, handshake: dict | None = None, config: object = True,
        reject_lists: bool = False,
    ) -> None:
        # True: a `start` with vocabulary or replacements is answered `error INVALID_CONFIG`
        # (no `ready`), as a server whose limits differ from the gateway's.
        self.reject_lists = reject_lists
        self.starts: list[dict] = []  # every `start` received, accepted or not
        self.token = token  # if set, `start` must carry it (as the real one with AUTH_TOKEN)
        self.handshake = handshake  # replaces `ready` (e.g. an `error` frame or a v1 `ready`)
        # `ready.config`: True = as the real server with vocabulary support (`vocabulary_used` and
        # `replacements_used` count what `start` carried); False = an older server (no `config`
        # at all); anything else is sent as it is (an odd shape).
        self.config = config
        self.conns: list[Conn] = []
        self._new: asyncio.Queue[Conn] = asyncio.Queue()
        self._server = None
        self.port = 0

    @property
    def url(self) -> str:
        return f"127.0.0.1:{self.port}"

    async def _handler(self, ws) -> None:
        start = json.loads(await ws.recv())
        self.starts.append(start)
        if self.handshake is not None:
            await ws.send(json.dumps(self.handshake))
            await ws.close(1008)
            return
        if self.reject_lists and (start.get("vocabulary") or start.get("replacements")):
            await ws.send(json.dumps(
                {"type": "error", "message": "vocabulary too long: Zq7Termino", "code": "INVALID_CONFIG"}
            ))
            await ws.close(1008)
            return
        if self.token is not None and start.get("token") != self.token:
            await ws.send(json.dumps({"type": "error", "message": "Invalid token", "code": "AUTH_FAILED"}))
            await ws.close(1008)
            return
        ready: dict = {"type": "ready", "protocol": 2, "session_id": f"s{len(self.conns) + 1}"}
        if self.config is True:
            ready["config"] = {
                "language": start.get("language", "es"),
                "vocabulary_used": len(start.get("vocabulary", [])),
                "replacements_used": len(start.get("replacements", [])),
            }
        elif self.config is not False:
            ready["config"] = self.config
        await ws.send(json.dumps(ready))
        conn = Conn(ws, start)
        self.conns.append(conn)
        await self._new.put(conn)
        try:
            async for msg in ws:
                conn.received.append(msg if isinstance(msg, bytes) else json.loads(msg))
                conn._changed.set()
        except websockets.ConnectionClosed:
            pass
        conn._changed.set()

    async def next_conn(self, timeout: float = 3.0) -> Conn:
        return await asyncio.wait_for(self._new.get(), timeout)

    async def __aenter__(self) -> FakeTranscriberV2:
        self._server = await websockets.serve(self._handler, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_exc) -> None:
        self._server.close()
        await self._server.wait_closed()
