"""`current_actor`: el `Actor` de la petición sale del principal (ADR de autorización)."""

import pytest
from starlette.requests import Request

from fogar_gateway.api.deps import Caller, Machine, PersonalCaller, current_actor
from fogar_gateway.db.models import MembershipRecord, UserRecord
from fogar_gateway.models.schemas import Client
from fogar_gateway.services.scopes import ALL_SCOPES


def _request(request_id: str | None = "req-1") -> Request:
    state = {"request_id": request_id} if request_id else {}
    return Request({"type": "http", "state": state, "headers": []})


def _device(scopes, user_id=None) -> Client:
    return Client(
        id="dev1", key_hash="h", is_active=True, user_id=user_id, home_id="home",
        scopes=frozenset(scopes),
    )


def _personal(role: str, scopes) -> PersonalCaller:
    return PersonalCaller(
        _device(scopes, user_id="u1"),
        UserRecord(id="u1", username="ana", display_name="Ana", password_hash="x"),
        MembershipRecord(user_id="u1", home_id="home", role=role),
    )


async def test_machine_is_system():
    actor = await current_actor(_request(), Machine())
    assert (actor.kind, actor.role, actor.home_id, actor.user_id, actor.device_id) == (
        "system", "owner", None, None, None,
    )
    assert actor.scopes == ALL_SCOPES and actor.channel == "http" and actor.trace_id == "req-1"


@pytest.mark.parametrize("role", ["owner", "admin", "member"])
async def test_personal_device_is_its_person_with_the_role_of_this_request(role):
    actor = await current_actor(_request(), _personal(role, {"home:admin", "home:read"}))
    assert (actor.kind, actor.role, actor.user_id, actor.device_id, actor.home_id) == (
        "person", role, "u1", "dev1", "home",
    )
    assert actor.scopes == {"home:admin", "home:read"}


async def test_household_device_is_unknown_and_member():
    actor = await current_actor(_request(), Caller(_device({"home:read", "home:control"})))
    assert (actor.kind, actor.role, actor.user_id, actor.device_id) == ("unknown", "member", None, "dev1")


async def test_personal_device_without_a_loaded_person_is_unknown():
    # No debería pasar (`_caller_from_bearer` siempre la carga), pero si pasa, falla cerrado.
    actor = await current_actor(_request(), Caller(_device({"home:admin"}, user_id="u1")))
    assert (actor.kind, actor.role, actor.user_id) == ("unknown", "member", None)


async def test_a_role_outside_the_three_is_member():
    actor = await current_actor(_request(), _personal("root", {"home:admin"}))
    assert (actor.kind, actor.role) == ("person", "member")


async def test_without_request_id_it_still_has_a_trace_id():
    a = await current_actor(_request(None), Machine())
    b = await current_actor(_request(None), Machine())
    assert a.trace_id and b.trace_id and a.trace_id != b.trace_id
