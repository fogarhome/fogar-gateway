"""BodySizeLimitMiddleware reads the body only for the methods that carry one (#357)."""

import pytest
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from fogar_gateway.core.body_limit import BodySizeLimitMiddleware


async def _run(method: str) -> list[str]:
    calls: list[str] = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive():
        calls.append("receive")
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        pass

    scope = {"type": "http", "method": method, "path": "/healthz", "headers": []}
    await BodySizeLimitMiddleware(app)(scope, receive, send)
    return calls


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
async def test_bodyless_methods_are_not_buffered(method):
    assert await _run(method) == []


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_methods_with_a_body_are_still_read_for_the_cap(method):
    assert await _run(method) == ["receive"]



MIB = 1024 * 1024


async def _post(path: str, chunks: list[bytes], headers=(), read=True) -> tuple[int, int]:
    """`(status, chunks taken from the network)` of a POST whose app answers 200, reading its body if
    `read` or 401 without touching it."""
    taken = 0

    async def app(scope, receive, send):
        if not read:
            await JSONResponse({}, status_code=401)(scope, receive, send)
            return
        try:
            await Request(scope, receive).body()
            status = 200
        except HTTPException as e:
            status = e.status_code
        await JSONResponse({}, status_code=status)(scope, receive, send)

    async def receive():
        nonlocal taken
        taken += 1
        return {"type": "http.request", "body": chunks[taken - 1], "more_body": taken < len(chunks)}

    statuses = []

    async def send(message):
        statuses.append(message.get("status"))

    scope = {"type": "http", "method": "POST", "path": path, "headers": list(headers)}
    await BodySizeLimitMiddleware(app)(scope, receive, send)
    return statuses[0], taken


async def test_only_a_message_may_be_larger_and_it_is_not_read_before_its_route_asks():
    message = "/conversations/c1/messages"
    big = [bytes(MIB)] * 3
    assert await _post(message, big) == (200, 3)
    assert await _post(message, big, read=False) == (401, 0)
    assert await _post(message, [bytes(MIB)] * 12) == (413, 10)
    assert await _post(message, big, [(b"content-length", b"9437185")]) == (413, 0)
    for other in ("/conversations", "/conversations/c1/messages/m1/speech", "/conversations/c1/messages/",
                  "/x/conversations/c1/messages", "/conversations/a/b/messages", "/v1/chat/completions"):
        assert (await _post(other, big))[0] == 413, other
