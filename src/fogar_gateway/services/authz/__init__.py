"""La capa de autorización centralizada (ADR 2026-12-04). Nunca importa de `api/`."""

from fogar_gateway.services.authz.engine import (
    actor_from_principal,
    authorize,
    channel_decision,
    device_actor,
    policy_errors,
    safe_authorize,
    speaks_for_home,
    usable_levels,
)
from fogar_gateway.services.authz.model import (
    LEVELS,
    Action,
    Actor,
    ActorKind,
    Channel,
    Decision,
    DenyReason,
    Effect,
    Level,
    Override,
    Resource,
)
from fogar_gateway.services.authz.principal import Caller, Machine, PersonalCaller, Principal
from fogar_gateway.services.authz.registry import ACTIONS

__all__ = [
    "ACTIONS", "LEVELS", "Action", "Actor", "ActorKind", "Caller", "Channel", "Decision",
    "DenyReason", "Effect", "Level", "Machine", "Override", "PersonalCaller", "Principal",
    "Resource", "actor_from_principal", "authorize", "channel_decision", "device_actor",
    "policy_errors", "safe_authorize", "speaks_for_home", "usable_levels",
]
