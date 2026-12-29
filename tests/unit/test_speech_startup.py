"""CI1: the speech providers' start() run at once in the lifespan, with #110's error rules."""

import asyncio
import logging
import time

import pytest

from fogar_gateway.main import start_speech_providers


class Provider:
    def __init__(self, name: str, start) -> None:
        self.name = name
        self._start = start

    async def start(self) -> None:
        await self._start()


async def test_starts_overlap_so_startup_waits_for_the_slowest_not_the_sum():
    both = asyncio.Barrier(2)

    async def meet():
        # Serial starts would never meet: the first one times out and is logged as a failure.
        await asyncio.wait_for(both.wait(), 5)
        await asyncio.sleep(0.4)

    t0 = time.perf_counter()
    await start_speech_providers(Provider("stt", meet), Provider("tts", meet))
    assert time.perf_counter() - t0 < 0.75  # one 0.4 s probe, not two


async def test_a_failing_start_is_logged_by_type_and_the_other_still_starts(caplog):
    started = []

    async def boom():
        raise RuntimeError("secret-provider-detail")

    async def ok():
        started.append("tts")

    with caplog.at_level(logging.ERROR, logger="fogar_gateway.main"):
        await start_speech_providers(Provider("stt", boom), Provider("tts", ok))
    assert started == ["tts"]
    assert "Speech provider stt failed to start (RuntimeError)" in caplog.text
    assert "secret-provider-detail" not in caplog.text


async def test_a_cancellation_inside_a_start_is_reraised_after_the_other_finishes():
    finished = []

    async def cancelled():
        raise asyncio.CancelledError

    async def slow():
        await asyncio.sleep(0.05)
        finished.append("tts")

    with pytest.raises(asyncio.CancelledError):
        await start_speech_providers(Provider("stt", cancelled), Provider("tts", slow))
    assert finished == ["tts"]


async def test_cancelling_startup_cancels_both_starts():
    entered, seen = asyncio.Barrier(3), []

    async def forever():
        try:
            await entered.wait()
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            seen.append("cancelled")
            raise

    task = asyncio.create_task(
        start_speech_providers(Provider("stt", forever), Provider("tts", forever))
    )
    await asyncio.wait_for(entered.wait(), 5)  # serial starts never all meet: fail, not hang
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert seen == ["cancelled", "cancelled"]
