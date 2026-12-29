# ruff: noqa: F401, F811 — fixture de otro test del repo
"""El tope de 100 grupos se cumple también con creaciones a la vez: mirar la lista y crear el grupo
van juntos (un solo proceso por base de datos). OpenClaw falso con 99 grupos que tarda en contestar
la lista hasta que han llegado todas."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock

from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from tests.integration.test_admin_conversations import user


class _SlowOpenClaw:
    def __init__(self, burst: int) -> None:
        self.groups = [f"g{i}" for i in range(99)]
        self.burst = burst
        self.lists = 0

    def _catalog(self) -> dict:
        return {"groups": [{"name": n, "position": i} for i, n in enumerate(self.groups)]}

    async def request(self, method, params=None, timeout=10.0):
        if method.startswith("fogar."):
            raise OrchestratorRequestError("orchestrator_unavailable")
        if method == "sessions.groups.list":
            self.lists += 1
            snap = self._catalog()
            for _ in range(30):  # hasta 0,3 s: si nada serializa, las demás llegan mientras tanto
                if self.lists >= self.burst:
                    break
                await asyncio.sleep(0.01)
            return snap
        if method == "sessions.groups.create":
            if params["name"] not in self.groups:
                self.groups.append(params["name"])
            return {"ok": True, **self._catalog()}
        return {"sessions": [], "hasMore": False}


def test_creating_groups_at_once_keeps_the_limit(client, user, mock_orchestrator):
    burst = 20
    fake = _SlowOpenClaw(burst)
    mock_orchestrator.request = AsyncMock(wraps=fake.request)
    with ThreadPoolExecutor(burst) as pool:
        codes = list(pool.map(
            lambda i: client.post("/conversations/groups", json={"name": f"nuevo-{i}"},
                                  headers=user).status_code,
            range(burst),
        ))
    assert len(fake.groups) == 100, (len(fake.groups), sorted(codes))
    assert sorted(codes) == [201] + [409] * (burst - 1)
