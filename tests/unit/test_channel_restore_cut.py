"""A message to a session OpenClaw archived is sent once more after restoring it (#650), but
never when its sender left (retired, disabled, cut) or the channel closed meanwhile."""

import asyncio

from fogar_gateway.services.openclaw.failures import ORCHESTRATOR_ERROR
from fogar_gateway.services.orchestration import OrchestratorError
from tests.fakes.bridge import wait_until
from tests.unit.test_channel_queue import _channel


class _ArchivedOpenClaw:
    """A session OpenClaw archived on its own: the first `chat.send` is refused, and restoring it
    (`sessions.patch`) waits for `patched`."""

    def __init__(self) -> None:
        self.sends: list[str] = []
        self.patches: list[dict] = []
        self.patched = asyncio.Event()
        self.in_patch = asyncio.Event()
        self.aborted: list[str] = []

    async def send(self, text, session_key, *, queue_mode=None, attachments=()):
        self.sends.append(text)
        if len(self.sends) == 1:
            raise OrchestratorError(ORCHESTRATOR_ERROR)
        return f"r{len(self.sends)}"

    async def request(self, method, params=None, *a, **kw):
        if method == "chat.history":
            return {"sessionId": "sid-1", "sessionInfo": {"archived": True}, "messages": []}
        if method == "sessions.patch":
            self.patches.append(params)
            self.in_patch.set()
            await self.patched.wait()
            return {"ok": True}
        return {}

    async def abort_run(self, session_key, run_id):
        self.aborted.append(run_id)

    async def abort(self, session_key):
        self.aborted.append("*")


async def test_a_restored_session_gets_the_message_once_more():
    oc = _ArchivedOpenClaw()
    oc.patched.set()
    hub, channel, subscriber, _dispatcher = _channel(oc)
    await channel.send_user_message(subscriber, "hola")
    assert oc.sends == ["hola", "hola"]
    assert len(oc.patches) == 1
    await hub.aclose(1.0)


async def test_a_send_cut_while_restoring_does_not_go_out_again():
    """Its sender's session is closed (`close_all`: retired, disabled, rights taken) while the
    session is restored: the restore may finish, the message is not sent again."""
    oc = _ArchivedOpenClaw()
    hub, channel, subscriber, _dispatcher = _channel(oc)
    sending = asyncio.create_task(channel.send_user_message(subscriber, "hola"))
    await asyncio.wait_for(oc.in_patch.wait(), 2)
    sending.cancel()
    await asyncio.gather(sending, return_exceptions=True)
    oc.patched.set()
    await wait_until(lambda: channel._acks == 0, timeout=2)
    await asyncio.sleep(0.05)
    assert oc.sends == ["hola"]
    assert oc.aborted == []
    await hub.aclose(1.0)


async def test_a_send_of_a_channel_closed_while_restoring_does_not_go_out_again():
    oc = _ArchivedOpenClaw()
    hub, channel, subscriber, _dispatcher = _channel(oc)
    sending = asyncio.create_task(channel.send_user_message(subscriber, "hola"))
    await asyncio.wait_for(oc.in_patch.wait(), 2)
    closing = asyncio.create_task(channel.aclose(1.0))
    await asyncio.sleep(0.05)
    oc.patched.set()
    await asyncio.gather(sending, closing, return_exceptions=True)
    await asyncio.sleep(0.05)
    assert oc.sends == ["hola"]
    await hub.aclose(1.0)
