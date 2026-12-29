"""HTTP request body cap, enforced before any route parses the body (auditoría 3.0, D-3)."""

import re

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# No route but one takes more than a few KiB; 1 MiB matches the WebSocket message cap of `serve`.
MAX_BODY_BYTES = 1024 * 1024
# The exception, `POST /conversations/{id}/messages`: 6 MiB of files in base64 (8 MiB) and the rest.
# Its route reads the body itself once it knows who asks, so here it is only counted, not buffered.
MAX_MESSAGE_BODY_BYTES = 9 * 1024 * 1024
_MESSAGE_PATH = re.compile(r"/conversations/[^/]+/messages")
_TOO_LARGE = "request body too large"
# The methods whose routes parse a body (DELETE too: `DELETE /auth/devices/{id}` takes an
# optional one). The rest reach the app with their own `receive`: no body is buffered (#357).
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class BodySizeLimitMiddleware:
    """Reads the whole HTTP body first, counting the bytes actually received (Content-Length
    may be absent or lie, e.g. chunked), and answers 413 without calling the app if it is over
    MAX_BODY_BYTES (a message with files: see MAX_MESSAGE_BODY_BYTES). WebSocket and lifespan scopes, and the methods that take no body (GET, HEAD,
    OPTIONS), pass through untouched."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in _BODY_METHODS:
            await self.app(scope, receive, send)
            return
        if scope["method"] == "POST" and _MESSAGE_PATH.fullmatch(scope["path"]):
            if _declared_length(scope) > MAX_MESSAGE_BODY_BYTES:
                await JSONResponse({"detail": _TOO_LARGE}, status_code=413)(scope, receive, send)
            else:
                await self.app(scope, _counted(receive), send)
            return
        chunks: list[bytes] = []
        size = 0
        too_large = _declared_length(scope) > MAX_BODY_BYTES
        while not too_large:
            message = await receive()
            if message["type"] != "http.request":  # http.disconnect: nobody to answer
                return
            body = message.get("body", b"")
            size += len(body)
            too_large = size > MAX_BODY_BYTES
            chunks.append(body)
            if not message.get("more_body", False):
                break
        if too_large:
            response = JSONResponse({"detail": _TOO_LARGE}, status_code=413)
            await response(scope, receive, send)
            return

        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            return await receive()  # http.disconnect for streaming responses

        await self.app(scope, replay, send)


def _counted(receive: Receive) -> Receive:
    """`receive` that fails with 413, inside the route that reads, over MAX_MESSAGE_BODY_BYTES."""
    size = 0

    async def counted() -> Message:
        nonlocal size
        message = await receive()
        size += len(message.get("body", b""))
        if size > MAX_MESSAGE_BODY_BYTES:
            raise HTTPException(status_code=413, detail=_TOO_LARGE)
        return message

    return counted


def _declared_length(scope: Scope) -> int:
    for name, value in scope.get("headers", ()):
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return 0
    return 0
