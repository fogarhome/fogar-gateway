"""`services/ha/policy.py` es una vista sobre `authorize`: la tabla vieja, congelada aquí tal como
estaba antes del cambio (copia literal de `decide` y `actor_kind` de #464), da lo mismo que la nueva
para todo el dominio."""

from itertools import product
from typing import Literal, get_args

import pytest

from fogar_gateway.api.deps import Caller, Machine
from fogar_gateway.db.models import MembershipRecord, UserRecord
from fogar_gateway.models.schemas import Client
from fogar_gateway.services.authz import Actor
from fogar_gateway.services.ha import policy
from fogar_gateway.services.ha.policy import Decision, actor_kind
from fogar_gateway.services.scopes import ALL_SCOPES
from fogar_gateway.services.stats import gateway_stats

WHO = {
    "machine": Actor("system", "owner", None, None, None, ALL_SCOPES, "http", ""),
    "admin": Actor("person", "admin", None, None, None, frozenset({"home:admin"}), "http", ""),
    "limited": Actor("unknown", "member", None, None, None, frozenset(), "http", ""),
    "otro": Actor("otro", "owner", None, None, None, ALL_SCOPES, "http", ""),  # type: ignore[arg-type]
}


def decide(actor, *args, **kwargs):
    return policy.decide(WHO[actor], *args, **kwargs)


def safe_decide(actor, *args, **kwargs):
    return policy.safe_decide(WHO[actor], *args, **kwargs)


# ── La política vieja, congelada ────────────────────────────────────────────────────────────
OldActorKind = Literal["machine", "admin", "limited"]


def _old_decide(actor, level, exposed, override) -> Decision:
    if override == "blocked":
        return Decision("deny", "entity_blocked")
    if override not in (None, "all_delicate"):
        raise ValueError("override")
    if actor not in get_args(OldActorKind):
        raise ValueError("actor")
    delicate = override == "all_delicate" or level != "everyday"
    if actor in ("machine", "admin"):
        return Decision("confirm") if delicate else Decision("allow")
    if exposed is not True:
        return Decision("deny", "not_exposed")
    if delicate:
        return Decision("deny", "delicate_requires_admin")
    return Decision("allow")


def _old_actor_kind(principal) -> str:
    if isinstance(principal, Machine):
        return "machine"
    return "admin" if "home:admin" in principal.device.scopes else "limited"


ACTORS = ("machine", "admin", "limited")
LEVELS = ("everyday", "delicate", "raro", "", None)  # los dos del catálogo y valores fuera de él
EXPOSED = (True, False, None, "sí", 1)
OVERRIDES = (None, "all_delicate", "blocked")


@pytest.mark.parametrize(("actor", "level", "exposed", "override"), list(product(ACTORS, LEVELS, EXPOSED, OVERRIDES)))
def test_decide_is_the_old_table(actor, level, exposed, override):
    assert decide(actor, level, exposed, override) == _old_decide(actor, level, exposed, override)


def test_the_view_covers_the_whole_old_table():
    assert len(list(product(ACTORS, LEVELS, EXPOSED, OVERRIDES))) == 225


def test_invalid_actor_or_override_is_a_policy_error_deny():
    # Un ajuste inválido levanta (como antes) y `safe_decide` lo convierte en deny; un tipo de actor
    # inválido ya lo deniega `authorize`.
    with pytest.raises(ValueError):
        decide("admin", "everyday", True, "raro")
    assert safe_decide("admin", "everyday", True, "raro") == Decision("deny", "policy_error")
    assert gateway_stats.snapshot()["home_assistant"]["policy_errors"] == 1
    assert decide("otro", "everyday", True, None) == Decision("deny", "policy_error")


def _caller(scopes, role=None) -> Caller:
    device = Client(
        id="c", key_hash="h", is_active=True, user_id="u" if role else None, scopes=frozenset(scopes)
    )
    if role is None:
        return Caller(device)
    return Caller(
        device,
        UserRecord(id="u", username="a", display_name="A", password_hash="x"),
        MembershipRecord(user_id="u", home_id="home", role=role),
    )


SCOPE_SETS = (
    set(), {"home:read"}, {"home:control"}, {"home:read", "home:control"},
    {"home:admin", "home:read", "home:control"}, {"home:admin"},
)


def test_actor_kind_is_the_old_one_for_every_reachable_principal():
    # Alcanzables: un aparato del hogar nunca tiene `home:admin` (tope) ni un member (tope).
    principals = [Machine()]
    for scopes in SCOPE_SETS:
        for role in ("owner", "admin"):
            principals.append(_caller(scopes, role))
        if "home:admin" not in scopes:
            principals += [_caller(scopes, "member"), _caller(scopes)]
    for p in principals:
        assert actor_kind(p) == _old_actor_kind(p)


def test_actor_kind_admin_now_also_needs_an_admin_role():
    # Inalcanzable hoy (el tope de member no incluye `home:admin`), pero la regla única del ADR es
    # «home:admin en el aparato Y rol admin/owner».
    assert actor_kind(_caller({"home:admin"}, "member")) == "limited"
    assert _old_actor_kind(_caller({"home:admin"}, "member")) == "admin"


def test_policy_module_does_not_import_from_api():
    import inspect

    assert "fogar_gateway.api" not in inspect.getsource(policy)
