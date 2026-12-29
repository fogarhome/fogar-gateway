# ruff: noqa: F811 — el fixture `world` se importa de test_authz_unknown_reads
"""`/system/state` (y su stream) con sesiones vivas no enseña a un admin el id de la conversación
privada de otra persona: el mismo criterio que `/home/audit` (`foreign_conversations`). La máquina
las ve todas."""

import json

from tests.integration.test_auth import _add_user
from tests.integration.test_authz_routes import _conversation
from tests.integration.test_authz_unknown_reads import (  # noqa: F401 — fixtures
    SCOPES_ADMIN,
    _add,
    world,
)


class _Bridge:
    def __init__(self, sid: str, conv_id: str) -> None:
        self._row = {"session_id": sid, "client_id": "d", "client_name": "x",
                     "conversation": {"id": conv_id, "agent": "main"}}

    def snapshot(self) -> dict:
        return dict(self._row)


def _seen(body: dict) -> dict:
    return {s["session_id"]: s for s in body["sessions"]}


def test_live_sessions_mask_the_private_conversations_of_others(
    client, world, db_engine, admin_headers, monkeypatch
):
    ana = _add_user(db_engine, "ana-state", "member")
    admin_id = _add_user(db_engine, "admin-state", "admin")
    admin = _add(db_engine, "movil-admin-state", SCOPES_ADMIN, admin_id)
    own = _conversation(db_engine, "c-admin-state", admin_id)
    hers = _conversation(db_engine, "c-ana-state", ana)
    home = _conversation(db_engine, "c-hogar-state", None)
    bridges = [_Bridge("s-own", own), _Bridge("s-hers", hers), _Bridge("s-home", home)]
    monkeypatch.setattr(client.app.state.client_registry, "bridges", lambda: bridges)

    r = client.get("/system/state", headers=admin)
    assert r.status_code == 200, r.text
    rows = _seen(r.json())
    assert rows["s-hers"]["conversation"] is None and rows["s-hers"]["masked"] is True, rows["s-hers"]
    assert rows["s-own"]["conversation"]["id"] == own and rows["s-own"]["masked"] is False
    assert rows["s-home"]["conversation"]["id"] == home
    assert hers not in r.text

    with client.stream("GET", "/system/state/stream", headers=admin) as s:
        line = next(ln for ln in s.iter_lines() if ln.startswith("data: "))
    assert hers not in line
    assert _seen(json.loads(line[len("data: "):]))["s-hers"]["masked"] is True

    machine = _seen(client.get("/system/state", headers=admin_headers).json())
    assert machine["s-hers"]["conversation"]["id"] == hers and machine["s-hers"]["masked"] is False
