"""A streaming response that always finishes its generator."""

from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send


class ClosingStreamingResponse(StreamingResponse):
    """`StreamingResponse` for an async generator with cleanup in its `finally`.

    Starlette does not close the generator. If the client goes away while a chunk is being sent, the
    generator stays suspended in its `yield` and its `finally` waits for the garbage collector: a
    device would look connected, or a turn keep running, for as long as that takes."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.body_iterator.aclose()  # type: ignore[attr-defined]  # always a generator here
