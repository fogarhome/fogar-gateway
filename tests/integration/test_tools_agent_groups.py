"""Lo que puede usar un agente de Fogar (#646) también lo mira el gateway al servir sus herramientas: sin
«casa», o mientras se comprueba, no hay `ha_*` aunque un run de OpenClaw las pida."""

from types import SimpleNamespace

import pytest
from sqlmodel import Session

from fogar_gateway.db.models import PersonalAgentRecord
from fogar_gateway.services.conversations import Conversation
from fogar_gateway.services.ha import agent_tools
from fogar_gateway.services.tools import calls as calls_mod
from fogar_gateway.services.tools import store as tools_store
from fogar_gateway.services.tools.calls import PluginCall, ToolCalls
from fogar_gateway.services.tools.catalog import ToolCatalog
from tests.unit.test_ha_agent_tools import FakeHome, ent
from tests.unit.test_ha_agent_tools import seen as seen

AGENT = "comun"
SK = f"agent:{AGENT}:fogar-house"
CONV = Conversation("house", "panel", AGENT, SK, "panel", None, "home", None)


def _calls(monkeypatch) -> ToolCalls:
    monkeypatch.setattr(tools_store, "record_call", lambda **kw: None)
    monkeypatch.setattr(tools_store, "speaker_actions", lambda *a: None)
    monkeypatch.setattr(tools_store, "actor_now", lambda who: who)

    async def no_audit(*a, **kw):
        return None

    monkeypatch.setattr(calls_mod, "audit", no_audit)
    catalog = ToolCatalog()
    agent_tools.register(catalog, FakeHome(ent("light.salon", "Luz salón", state="on")))  # type: ignore[arg-type]
    index = SimpleNamespace(get=lambda sk: CONV if sk == SK else None)
    return ToolCalls(catalog, SimpleNamespace(device=lambda cid: None), index)


@pytest.mark.parametrize(
    ("row", "ok"),
    [
        (None, True),  # uno que Fogar no gestiona: lo que diga OpenClaw
        ({"state": "ready", "tools": "web,home"}, True),
        ({"state": "ready", "tools": "web,tv"}, False),
        ({"state": "pending", "tools": "web,home", "workspace": "w"}, False),
    ],
    ids=["no-gestionado", "con-casa", "sin-casa", "comprobandose"],
)
async def test_ha_only_for_an_agent_with_home_and_ready(seen, monkeypatch, db_engine, row, ok):
    if row is not None:
        with Session(db_engine) as s:
            s.add(PersonalAgentRecord(agent_id=AGENT, user_id=None, shared=True, **row))
            s.commit()
    result = await _calls(monkeypatch).handle(PluginCall("p-1", "ha_search", {"query": "luz"}, SK, AGENT, "r1", "tc-1"))
    assert result.ok is ok, result


@pytest.mark.parametrize(
    "row",
    [{"state": "ready", "tools": "web,tv"}, {"state": "pending", "tools": "web,home", "workspace": "w"}],
    ids=["sin-casa", "comprobandose"],
)
async def test_nor_is_the_check_answered(seen, monkeypatch, db_engine, row):
    """La consulta previa de `ha_act` tampoco: ni pide una aprobación imposible ni dice qué hay en casa."""
    with Session(db_engine) as s:
        s.add(PersonalAgentRecord(agent_id=AGENT, user_id=None, shared=True, **row))
        s.commit()
    calls = _calls(monkeypatch)
    on = await calls.check(PluginCall("p-1", "ha_act", {"entity_id": "light.salon", "action": "turn_on"}, SK, AGENT, "r1", "tc-1"))
    ghost = await calls.check(PluginCall("p-2", "ha_act", {"entity_id": "light.nada", "action": "turn_on"}, SK, AGENT, "r1", "tc-2"))
    assert (on.decision, on.reason) == (ghost.decision, ghost.reason) == ("deny", "not_allowed")
