"""Agent selection and per-client policy enforcement.

Owns the cascade that picks the effective agent for a request, plus the
two policy checks (allowlist, global roster). Pure helper — no DB, no
FastAPI, no WebSocket. Translation of AgentPolicyError into wire formats
(close 4020/4021 / 403 JSON body) happens at the call sites.
"""

import re
from collections.abc import Collection
from typing import TYPE_CHECKING, Literal, Optional

from fogar_gateway.core.config import settings
from fogar_gateway.core.session_key import AGENT_ID_PATTERN

if TYPE_CHECKING:
    from fogar_gateway.models.schemas import ClientConfig
    from fogar_gateway.services.openclaw.models import GatewayInfo


# Nombre del *modelo* que anuncia `GET /v1/models`. No es un agente de OpenClaw:
# como `model` en /v1/chat/completions significa "sin agente explícito" (#217, G-36).
MODEL_ALIAS = "fogar-gateway"


def agent_from_model(model: str | None) -> str | None:
    """Traduce el campo `model` de la API OpenAI al agente *solicitado*.

    Devuelve None (sin agente explícito -> cascada de `resolve_agent`) para vacío,
    solo espacios o el alias `MODEL_ALIAS`; en otro caso, el nombre tal cual (un agente).
    """
    name = (model or "").strip()
    if not name or name.lower() == MODEL_ALIAS:
        return None
    return name


AgentPolicyKind = Literal["not_permitted", "not_ready", "not_available"]


class AgentPolicyError(Exception):
    """Raised when the requested agent violates per-client policy or the
    OpenClaw global roster.

    Attributes:
        kind: "not_permitted" — agent not in client_config.allowed_agents, or someone else's own
              "not_ready" — theirs, but Fogar is still checking it: worth another try
              "not_available" — agent not in gateway_info.agents
        agent_name: the offending agent, or None if no name is meaningful.
    """

    def __init__(self, kind: AgentPolicyKind, agent_name: str | None, message: str):
        super().__init__(message)
        self.kind = kind
        self.agent_name = agent_name


def agent_permitted(agent: str, allowed: Collection[str] | None, denied: Collection[str]) -> bool:
    """Si un aparato puede usar `agent`: está en su lista (None = todos) y no es de otra persona."""
    agent = agent.lower()
    return agent not in denied and (allowed is None or agent in {a.lower() for a in allowed})


def key_permitted(session_key: str, allowed: Collection[str] | None, denied: Collection[str]) -> bool:
    """Lo mismo con el agente de una `sessionKey`; una que no es de un agente no se limita."""
    parts = session_key.split(":")
    if len(parts) < 3 or parts[0] != "agent":
        return True
    return agent_permitted(parts[1], allowed, denied)


def resolve_agent(
    requested: str | None,
    client_config: Optional["ClientConfig"],
    gateway_info: Optional["GatewayInfo"],
) -> str:
    """Resolve the effective agent name for a request.

    Cascade (first non-empty-after-stripping wins):
      1. requested (handshake.agent or body.model)
      2. client_config.default_agent (if client_config is not None and set)
      3. client_config.household_agent (M20): the device's user's agent, or the home's for a
         home device, if set
      4. settings.DEFAULT_AGENT, the installation default (#245), if set
      5. gateway_info.default_agent_id (if gateway_info is not None)
      6. "main" (last-resort fallback)

    Policy checks, fail-fast in order:
      a. If client_config is not None and client_config.allowed_agents is
         not None (i.e. an explicit list, including []): the effective
         agent must be in the list. Otherwise AgentPolicyError("not_permitted", ...).
         Note: allowed_agents=None means "no restriction". Another person's own agent
         (client_config.denied_agents) is never permitted, wherever in the cascade it came from.
      b. If the agent was explicitly requested (i.e. `requested is not None`)
         AND gateway_info is not None: the effective agent must be in
         gateway_info.agents. Otherwise AgentPolicyError("not_available", ...).
         The roster check is skipped when the agent came from the cascade
         (client default / DEFAULT_AGENT / gateway default / "main") — these are
         trusted server-side configuration, not user input.

    Raises:
        AgentPolicyError: when policy (a) or roster (b) rejects the effective agent.
    """
    # Normalize once, here, so every caller (WS handshake.agent, REST body.model)
    # gets identical whitespace-only-is-absent handling instead of duplicating
    # (and potentially diverging on) `.strip() or None` at each call site.
    # Ids en minúsculas, como los usa OpenClaw (auditoría 3.0, C-1). Un id que OpenClaw no
    # admite no está disponible, haya roster o no (C-2: `model` de /v1, OpenClaw caído).
    requested = (requested or "").strip().lower() or None
    if requested is not None and not re.fullmatch(AGENT_ID_PATTERN, requested):
        raise AgentPolicyError("not_available", None, "Agent not available.")

    # 1. Cascade — pick the effective agent.
    if requested:
        effective = requested
    elif client_config is not None and client_config.default_agent:
        effective = client_config.default_agent
    elif client_config is not None and client_config.household_agent:
        effective = client_config.household_agent
    elif settings.DEFAULT_AGENT:
        effective = settings.DEFAULT_AGENT
    elif gateway_info is not None and gateway_info.default_agent_id:
        effective = gateway_info.default_agent_id
    else:
        effective = "main"
    effective = effective.lower()

    # 2a. Allowlist and other people's own agents.
    if client_config is not None and not agent_permitted(
        effective, client_config.allowed_agents, client_config.denied_agents
    ):
        raise AgentPolicyError(
            "not_ready" if effective in client_config.waiting_agents else "not_permitted",
            effective,
            f"Agent '{effective}' not permitted for this client.",
        )

    # 2b. Global roster check (only when agent was explicitly requested,
    # not when it came from the cascade — gateway/client defaults are
    # trusted configuration, not user input).
    if requested is not None and gateway_info is not None and effective not in gateway_info.agents:
        raise AgentPolicyError(
            "not_available",
            effective,
            f"Agent '{effective}' not available.",
        )

    return effective
