"""A cap on heavy requests at once (files going up or down), in all and per person."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from weakref import WeakValueDictionary

from starlette.exceptions import HTTPException


class Slots:
    """`total` at once, `each` per person, so that a slow client only holds up its own. Waits up to
    `wait_s` for each of the two: then 429 (theirs are taken) or 503 (all are)."""

    def __init__(self, total: int, each: int, wait_s: float = 10.0) -> None:
        self._all, self._each, self._wait_s = asyncio.Semaphore(total), each, wait_s
        # Weak: a person's semaphore lives while a request of theirs holds it or waits for it.
        self._of: WeakValueDictionary[str, asyncio.Semaphore] = WeakValueDictionary()

    @asynccontextmanager
    async def hold(self, who: str) -> AsyncIterator[None]:
        mine = self._of.setdefault(who, asyncio.Semaphore(self._each))
        await self._take(mine, 429, "too_many_transfers")
        try:
            await self._take(self._all, 503, "transfers_busy")
            try:
                yield
            finally:
                self._all.release()
        finally:
            mine.release()

    async def _take(self, slots: asyncio.Semaphore, status: int, code: str) -> None:
        try:
            async with asyncio.timeout(self._wait_s):
                await slots.acquire()
        except TimeoutError:
            raise HTTPException(status, code, headers={"Retry-After": "5"}) from None
