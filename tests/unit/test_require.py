"""`require(action)`: un `confirm` nunca pasa como allow; un acto sensible no se registra con él."""

import pytest
from fastapi import HTTPException

from fogar_gateway.api import deps
from fogar_gateway.api.deps import require
from fogar_gateway.services.authz import ACTIONS, Action, Actor, Decision, Resource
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


def _record(monkeypatch):
    rows = []

    async def fake(actor, decision, **fields):
        rows.append(decision)

    monkeypatch.setattr(deps, "audit", fake)
    return rows


async def test_enforce_keeps_the_wire_codes_and_audits_the_fine_reason(monkeypatch):
    rows = _record(monkeypatch)
    manage = ACTIONS["home.users.update"]
    admin = Actor("person", "admin", "home", "u2", "d2", ALL_SCOPES, "http", "t2")
    with pytest.raises(HTTPException) as e:
        await deps.enforce(admin, manage, Resource("person", "u1", owner=True))
    assert (e.value.status_code, e.value.detail) == (403, "owner_only")
    member = Actor("person", "member", "home", "u3", "d3", ALL_SCOPES, "http", "t3")
    with pytest.raises(HTTPException) as e:
        await deps.enforce(member, manage, Resource("person", "u1", owner=False))
    assert (e.value.status_code, e.value.detail) == (403, "missing_scope")
    assert e.value.headers["WWW-Authenticate"].endswith('scope="home:admin"')
    assert [d.reason for d in rows] == ["owner_required", "insufficient_role"]  # lo fino, solo a la auditoría


async def test_enforce_hides_a_conversation_that_is_not_visible_as_a_404(monkeypatch):
    rows = _record(monkeypatch)
    me = Actor("person", "member", "home", "u1", "d1", frozenset(), "http", "t")
    private = Resource("conversation", "c", home_id="home", owner_user_id="u2")
    with pytest.raises(HTTPException) as e:
        await deps.enforce(me, ACTIONS["conversations.read"], private)
    assert (e.value.status_code, e.value.detail) == (404, "Conversation not found")
    with pytest.raises(HTTPException) as e:
        await deps.enforce(me, ACTIONS["conversations.read"], private, not_found="conversation_not_found")
    assert e.value.detail == "conversation_not_found"
    assert [d.reason for d in rows] == ["not_visible", "not_visible"]  # un deny siempre deja fila


async def test_enforce_leaves_the_row_of_a_manage_change_to_its_transaction(monkeypatch):
    rows = _record(monkeypatch)
    await deps.enforce(BOSS, ACTIONS["home.update"])  # el cambio: lo apunta la ruta con `add_audit`
    assert rows == []
    await deps.enforce(BOSS, ACTIONS["pairing.list"])  # una lectura manage no cambia nada: aquí
    assert [d.action for d in rows] == ["pairing.list"]
    await deps.enforce(BOSS, ACTIONS["self.me.update"])  # `audited`: un operate que importa
    await deps.enforce(BOSS, ACTIONS["self.me.read"])  # un read normal, no
    assert [d.action for d in rows] == ["pairing.list", "self.me.update"]


def test_a_sensitive_act_cannot_be_registered_with_require():
    with pytest.raises(ValueError, match="enforce"):
        require(Action("test.act", "sensitive"))
    require(Action("test.read", "sensitive", read_only=True))  # una lectura sí
    require(Action("test.manage", "manage"))
