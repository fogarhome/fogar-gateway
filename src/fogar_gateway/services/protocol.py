from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from fogar_gateway.services.attachments import Attachment


@runtime_checkable
class OrchestratorProtocol(Protocol):
    """What the gateway needs from the orchestrator (OpenClaw). Since 5.0 PR 2b.3 every turn,
    WebSocket or /v1, goes through its conversation's channel (services/channel.py): `send`
    and `abort_run` by `runId`; the reply comes as frames through the dispatcher. Nothing
    aborts a whole `sessionKey`."""

    async def connect(self) -> None: ...
    async def close(self) -> None: ...

    async def ping(self, *, wake: bool = False) -> bool:
        """True if OpenClaw answers. `wake`: a device is waiting, so a reconnection sleeping its
        backoff retries now (rate-limited); never from a public probe."""
        ...

    async def send(
        self, text: str, session_key: str, *, queue_mode: str | None = None,
        attachments: Sequence[Attachment] = (),
    ) -> str:
        """`chat.send` without waiting for the reply: the ack's `runId`. Raises
        `OrchestratorError` with a stable code (services/orchestration.py) if it fails."""
        ...

    async def abort_run(self, session_key: str, run_id: str) -> bool:
        """`chat.abort` of that run only (a queued one too). False if it could not go out (no
        connection): the caller owes it for the reconnection. Never raises an Exception."""
        ...

    async def request(self, method: str, params: dict, timeout: float = ...) -> dict: ...

    async def media(self, source: str, session_key: str, message_id: str) -> bytes | None:
        """A file of a message of that session; None if OpenClaw no longer has it. Raises
        `OrchestratorRequestError` with a stable code."""
        ...

    async def artifact(self, artifact_id: str, session_key: str) -> bytes:
        """A file of a reply of that session. Raises `OrchestratorRequestError` with a stable code, also
        one of `attachment_*`."""
        ...
