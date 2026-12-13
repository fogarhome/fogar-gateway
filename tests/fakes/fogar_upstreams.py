"""Upstreams fogar falsos (transcriber y TTS) en el puerto 0, para la batería de contrato.

Hablan el protocolo real mínimo: transcriber (protocolo 2) `start` -> `ready`, audio
binario, `partial`/`final`, `commit` -> `final` (sin cerrar); TTS `auth` -> `auth_ok`, `token`*, `end` ->
binarios PCM16 + `done`.
"""

from __future__ import annotations

import asyncio
import json
from http import HTTPStatus

import websockets


def _ready_ok(connection, request):
    """`GET /ready` -> 200, como los servicios reales (el gateway lo usa en `probe()`)."""
    if request.path == "/ready":
        return connection.respond(HTTPStatus.OK, "ok\n")
    return None


class FakeTranscriber:
    def __init__(self, token: str | None = None) -> None:
        self.token = token  # si no es None, exige este token, como fogar-transcriber con auth
        # (text, is_final): False -> `partial`, True -> `final`
        self.on_audio: list[tuple[str, bool]] = []  # sent after the first audio frame
        self.on_end: list[tuple[str, bool]] = []  # sent on `commit` (a final always closes it)
        self.configs: list[dict] = []
        self.audio_frames = 0
        self._server = None
        self.port = 0

    async def _handler(self, ws) -> None:
        cfg = json.loads(await ws.recv())
        self.configs.append(cfg)
        if self.token is not None and cfg.get("token") != self.token:
            # Forma real (StreamingSession::handleConfig): error AUTH_FAILED y cierre 1008.
            await ws.send(json.dumps({"type": "error", "message": "Invalid token", "code": "AUTH_FAILED"}))
            await ws.close(1008)
            return
        await ws.send(json.dumps({"type": "ready", "protocol": 2, "session_id": "s"}))
        sent_audio = False

        async def emit(items, *, close: bool) -> None:
            for text, final in items:
                kind = "final" if final else "partial"
                await ws.send(json.dumps({"type": kind, "utterance": 1, "text": text, "complete": True}))
            if close and not any(final for _, final in items):
                await ws.send(json.dumps({"type": "final", "utterance": 1, "text": "", "complete": True}))

        try:
            async for msg in ws:
                if isinstance(msg, bytes):
                    self.audio_frames += 1
                    if not sent_audio:
                        sent_audio = True
                        await emit(self.on_audio, close=False)
                elif json.loads(msg).get("type") == "commit":
                    # As the real one: every commit gets one final and the connection stays open.
                    await emit(self.on_end, close=True)
        except websockets.ConnectionClosed:
            pass

    async def start(self) -> None:
        self._server = await websockets.serve(
            self._handler, "127.0.0.1", 0, process_request=_ready_ok
        )
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()


class FakeTts:
    def __init__(
        self, chunk: bytes = b"\x01\x00" * 240, chunks_per_reply: int = 3, token: str | None = None
    ) -> None:
        self.chunk = chunk
        self.token = token  # si no es None, exige este token, como fogar-speaker con auth
        self.chunks_per_reply = chunks_per_reply
        self.tokens: list[str] = []
        self.auths: list[dict] = []
        self._server = None
        self.port = 0

    async def _handler(self, ws) -> None:
        auth = json.loads(await ws.recv())
        self.auths.append(auth)
        if self.token is not None and auth.get("token") != self.token:
            # Forma real (README de fogar-speaker): `auth_error` y cierre 1008.
            await ws.send(json.dumps({"type": "auth_error", "reason": "Invalid token"}))
            await ws.close(1008, "Invalid token")
            return
        await ws.send(json.dumps({"type": "auth_ok"}))
        try:
            async for msg in ws:
                data = json.loads(msg)
                if data.get("type") == "token":
                    self.tokens.append(data["text"])
                elif data.get("type") == "end":
                    for _ in range(self.chunks_per_reply):
                        await ws.send(self.chunk)
                        await asyncio.sleep(0)
                    await ws.send(json.dumps({"type": "done"}))
        except websockets.ConnectionClosed:
            pass

    async def start(self) -> None:
        self._server = await websockets.serve(
            self._handler, "127.0.0.1", 0, process_request=_ready_ok
        )
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()
