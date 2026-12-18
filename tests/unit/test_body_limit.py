"""BodySizeLimitMiddleware reads the body only for the methods that carry one (#357)."""

import pytest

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

