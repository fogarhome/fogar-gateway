"""Conversation titles (#451) from the client's side (e2e harness: the real gateway against the
fake OpenClaw). OpenClaw does not title the gateway's `fogar-*` sessions, so after the first
accepted message the gateway does it: `sessions.title.prepare`, else the message's first
sentence, stored with `sessions.patch {key, autoLabel}`."""

import asyncio
import logging
import time

import pytest

from tests.integration.harness.conftest import assert_turns_paired
from tests.integration.harness.test_conversations import run_turn


async def _rows(harness) -> list[dict]:
    async with harness.admin() as admin:
        return (await admin.get("/conversations")).json()


async def _title(harness, conversation_id: str, timeout: float = 5.0) -> str | None:
    """The title `GET /conversations` shows for the conversation, once it has one (or None)."""
    deadline = time.monotonic() + timeout
    while True:
        # The day's default conversation is listed once its first turn is counted, which happens in the
        # background: right after the turn it may not be there yet.
        title = next((r["title"] for r in await _rows(harness) if r["id"] == conversation_id), None)
        if title or time.monotonic() > deadline:
            return title
        await asyncio.sleep(0.05)


async def _settle(harness) -> None:
    """Lets any titling task finish (the gateway spawns it after the message is accepted)."""
    await asyncio.sleep(0.5)


async def test_the_first_turn_gives_the_conversation_the_prepared_title(harness):  # C1
    harness.openclaw.prepared_title = "Living room lights"
    me = await harness.connect()
    conversation = me.ready["conversation"]["id"]
    key = harness.session_key(me)
    await run_turn(me, "turn off the lights in the living room")

    assert await _title(harness, conversation) == "Living room lights"
    assert harness.openclaw.title_prepares == [
        {"agentId": "main", "message": "turn off the lights in the living room"}
    ]
    assert harness.openclaw.patches == [{"key": key, "autoLabel": "Living room lights"}]


@pytest.mark.parametrize("fail", [False, True], ids=["no_utility_model", "prepare_fails"])
@pytest.mark.parametrize(("text", "title"), [
    ("turn off the lights. And then the fan, please", "Turn off the lights"),
    ("word " * 40, "Word word word word word word word word word word word word…"),
], ids=["first_sentence", "cut_to_60"])
async def test_without_a_prepared_title_it_is_the_first_sentence(harness, fail, text, title):  # C2
    harness.openclaw.prepared_title = None
    harness.openclaw.fail_titles = fail
    me = await harness.connect()
    await run_turn(me, text)
    assert await _title(harness, me.ready["conversation"]["id"]) == title
    assert len(title) <= 60


async def test_a_titled_conversation_is_neither_asked_for_nor_changed(harness):  # C3
    harness.openclaw.prepared_title = "Model title"
    me = await harness.connect()
    conversation = me.ready["conversation"]["id"]
    # Someone named it by hand (`label`) before the first turn.
    harness.openclaw.add_session(harness.session_key(me), title="My own name")
    for text in ("first", "second", "third"):
        await run_turn(me, text)
    await _settle(harness)
    assert harness.openclaw.title_prepares == [] and harness.openclaw.patches == []
    assert await _title(harness, conversation) == "My own name"


async def test_later_turns_do_not_ask_again(harness):  # C3
    harness.openclaw.prepared_title = "Model title"
    me = await harness.connect()
    await run_turn(me, "first")
    assert await _title(harness, me.ready["conversation"]["id"]) == "Model title"
    harness.openclaw.prepared_title = "Another one"
    await run_turn(me, "second")
    await run_turn(me, "third")
    await _settle(harness)
    assert len(harness.openclaw.title_prepares) == 1 and len(harness.openclaw.patches) == 1
    assert await _title(harness, me.ready["conversation"]["id"]) == "Model title"


async def test_a_titling_failure_does_not_touch_the_turn_or_the_log(harness, caplog):  # C5
    caplog.set_level(logging.DEBUG)  # INFO (the prepare failure) and DEBUG included
    secret = "my-secret-diary-entry"
    harness.openclaw.fail_titles = True
    harness.openclaw.fail_patches = True
    me = await harness.connect()
    msgs = await run_turn(me, f"{secret}. more")
    await _settle(harness)
    assert harness.openclaw.patches  # it tried, and OpenClaw refused
    assert_turns_paired(me.messages)
    assert any(m.get("type") == "token" and "reply-" in m.get("text", "") for m in msgs if isinstance(m, dict))
    assert any("title" in r.getMessage().lower() for r in caplog.records)  # the failure was logged
    assert secret not in caplog.text and "diary" not in caplog.text
    # The turn after a failed titling works as usual.
    await run_turn(me, "next one")
    assert_turns_paired(me.messages)


async def test_a_slash_command_is_not_a_title_the_next_message_is(harness):  # C6
    harness.openclaw.prepared_title = None
    me = await harness.connect()
    conversation = me.ready["conversation"]["id"]
    await run_turn(me, "/new")
    await _settle(harness)
    assert harness.openclaw.title_prepares == [] and harness.openclaw.patches == []
    assert await _title(harness, conversation, timeout=0.3) is None

    await run_turn(me, "plan the trip to Rome")
    assert await _title(harness, conversation) == "Plan the trip to Rome"

