"""Contadores globales del gateway (#219). Solo contadores e IDs, nunca texto ni claves."""

import time
from collections import Counter
from datetime import UTC, datetime
from typing import Literal

CloseReason = Literal[
    "client_disconnect",
    "idle_timeout",
    "slow_client",
    "revoked",
    "agent_revoked",  # C-r6-1: su agente salió de allowed_agents (4020); la clave vale
    "scope_revoked",  # #410: perdió `conversations:write` (4011); la clave vale
    "conversation_deleted",  # eliminaron la conversación que había pedido (4100)
    "shutdown",
    "error",
    "unknown",
]

# Cómo acabó una acción sobre la casa (#464): los mismos valores que su registro.
HaActionOutcome = Literal[
    "ok",
    "denied",
    "confirmation_required",
    "ha_timeout",
    "ha_action_failed",
    "ha_unavailable",
    "audit_unavailable",  # un acto sensible que no se pudo auditar antes: no se mandó
    "invalid",
]


# Cómo acabó un `POST /home/devices/{id}/say` (#471): sus respuestas estables.
AnnounceOutcome = Literal[
    "ok",
    "invalid",
    "device_not_found",
    "device_not_allowed",
    "device_offline",
    "device_no_audio",
    "push_disabled",
    "tts_unavailable",
    "busy",
]


class GatewayStats:
    # Sin locks: todo se llama desde el event loop (medir es O(1)).
    def __init__(self) -> None:
        self.started_at = datetime.now(UTC)
        self.started_monotonic = time.monotonic()
        self.reset()

    def reset(self) -> None:
        self._sessions_opened = 0
        self._sessions_closed: Counter[str] = Counter()
        self._handshake_rejected: Counter[str] = Counter()
        self._turns: Counter[str] = Counter()
        self._turn_errors: Counter[str] = Counter()
        # Puente de Home Assistant (#457)
        self._ha_handshake_rejected: Counter[str] = Counter()
        self._ha_replaced = 0
        self._ha_frames_ignored: Counter[str] = Counter()
        # Túnel de la API WebSocket de HA (#462, I2)
        self._ha_tunnels: Counter[str] = Counter()
        self._ha_syncs: Counter[str] = Counter()
        self._ha_request_timeouts = 0
        self._ha_parts = 0
        self._ha_dropped: Counter[str] = Counter()
        # Control de la casa (#464, I3)
        self._ha_actions: Counter[str] = Counter()
        self._ha_policy_errors = 0
        # Hablar por un aparato (#471)
        self._announcements: Counter[str] = Counter()
        # Herramientas de los aparatos (#480): llamadas por `outcome`
        self._tool_calls: Counter[str] = Counter()

    def session_opened(self) -> None:
        self._sessions_opened += 1

    def session_closed(self, reason: CloseReason) -> None:
        self._sessions_closed[reason] += 1

    def handshake_rejected(self, reason: str) -> None:
        self._handshake_rejected[reason] += 1

    def turn_started(self, kind: Literal["normal", "push"]) -> None:
        self._turns[kind] += 1

    def turn_error(self, code: str) -> None:
        self._turn_errors[code] += 1

    def ha_handshake_rejected(self, reason: str) -> None:
        self._ha_handshake_rejected[reason] += 1

    def ha_replaced(self) -> None:
        self._ha_replaced += 1

    def ha_frame_ignored(self, kind: Literal["binary", "invalid", "unknown", "stale"]) -> None:
        self._ha_frames_ignored[kind] += 1

    def ha_tunnel(self, event: Literal["opened", "closed"]) -> None:
        self._ha_tunnels[event] += 1

    def ha_sync(self, result: Literal["ok", "failed"]) -> None:
        self._ha_syncs[result] += 1

    def ha_request_timeout(self) -> None:
        self._ha_request_timeouts += 1

    def ha_part(self) -> None:
        self._ha_parts += 1

    def ha_dropped(
        self, kind: Literal["too_large", "interrupted", "unknown_id", "before_open"]
    ) -> None:
        self._ha_dropped[kind] += 1

    def ha_action(self, outcome: HaActionOutcome) -> None:
        self._ha_actions[outcome] += 1

    def ha_policy_error(self) -> None:
        self._ha_policy_errors += 1

    def announcement(self, outcome: AnnounceOutcome) -> None:
        self._announcements[outcome] += 1

    def tool_call(self, outcome: str) -> None:
        self._tool_calls[outcome] += 1

    def snapshot(self) -> dict:
        # Lo de la auditoría y la autorización vive en sus módulos (contadores de proceso); import
        # local para que `stats` siga siendo una hoja que nadie arrastra en un ciclo.
        from fogar_gateway.services import audit
        from fogar_gateway.services.authz import policy_errors

        return {
            "audit": {
                "failed": audit.counters["failed"],
                "dropped_deny": audit.counters["dropped_deny"],
            },
            "authz": {"policy_errors": dict(policy_errors)},
            "sessions_opened": self._sessions_opened,
            "sessions_closed": dict(self._sessions_closed),
            "handshake_rejected": dict(self._handshake_rejected),
            "turns": {"normal": self._turns["normal"], "push": self._turns["push"]},
            "turn_errors": dict(self._turn_errors),
            "announcements": dict(self._announcements),
            "tools": {"calls": dict(self._tool_calls)},
            "home_assistant": {
                "handshake_rejected": dict(self._ha_handshake_rejected),
                "replaced": self._ha_replaced,
                "frames_ignored": dict(self._ha_frames_ignored),
                "tunnels": {
                    "opened": self._ha_tunnels["opened"],
                    "closed": self._ha_tunnels["closed"],
                },
                "syncs": {"ok": self._ha_syncs["ok"], "failed": self._ha_syncs["failed"]},
                "request_timeouts": self._ha_request_timeouts,
                "parts": self._ha_parts,
                "dropped": dict(self._ha_dropped),
                "actions": dict(self._ha_actions),
                "policy_errors": self._ha_policy_errors,
            },
        }


gateway_stats = GatewayStats()
