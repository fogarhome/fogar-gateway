"""`require(action)`: un `confirm` nunca pasa como allow; un acto sensible no se registra con él."""

import pytest
from fastapi import HTTPException

from fogar_gateway.api import deps
from fogar_gateway.api.deps import require
from fogar_gateway.services.authz import ACTIONS, Action, Actor, Decision
from fogar_gateway.services.scopes import ALL_SCOPES

BOSS = Actor("person", "owner", "home", "u1", "d1", ALL_SCOPES, "http", "t1")


async def test_a_sensitive_read_passes_for_an_admin():
    decision = await require(ACTIONS["home.users.list"])(BOSS)
    assert decision.effect == "allow"


async def test_a_confirm_decision_is_a_409_not_an_allow(monkeypatch):
    # Aunque una acción llegase aquí y la política pidiera confirmar, la ruta no se ejecuta.
    action = ACTIONS["home.users.list"]
    monkeypatch.setattr(
        deps, "safe_authorize",
        lambda *_a: Decision("confirm", None, action.level, action.id),
    )
    with pytest.raises(HTTPException) as e:
        await require(action)(BOSS)
    assert e.value.status_code == 409 and e.value.detail == {"code": "confirmation_required"}


def test_a_sensitive_act_cannot_be_registered_with_require():
    with pytest.raises(ValueError, match="enforce"):
        require(Action("test.act", "sensitive"))
    require(Action("test.read", "sensitive", read_only=True))  # una lectura sí
    require(Action("test.manage", "manage"))
