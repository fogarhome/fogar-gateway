import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints

from fogar_gateway.core.session_key import AGENT_ID_PATTERN
from fogar_gateway.services.ha.rules import HouseRules

# Modos de salida conocidos. Compartido por el handshake WS y la API admin (#122).
OutputMode = Literal["audio", "text", "status"]

# =====================================================================
# Identidad y configuración del cliente (BD local, src/fogar_gateway/db)
# =====================================================================


class Client(BaseModel):
    """Registro de cliente resuelto desde la BD local."""

    id: str
    key_hash: str  # nunca la clave: solo su hash (M20), con el que se revalida la sesión
    is_active: bool
    name: str = ""
    user_id: str | None = None  # M20: None = dispositivo del hogar; con valor, personal
    home_id: str = "home"
    # 5.0 (#410): los efectivos ahora, lo concedido ∩ el tope de hoy (services/scopes.py).
    scopes: frozenset[str] = frozenset()
    # Los agentes que puede usar ahora: los de su persona ∩ los del aparato. None = todos.
    agents: frozenset[str] | None = None
    # Las acciones que le permite el rol propio de su persona (`Actor.actions`). None = rol de serie.
    actions: frozenset[str] | None = None
    # Las reglas de la casa de su persona, o las de un miembro si es del hogar. None = ninguna.
    rules: HouseRules | None = None

    model_config = ConfigDict(extra="allow")


class ClientConfig(BaseModel):
    """Configuración por cliente leída desde la BD local."""

    stt_language: str = "es"
    stt_vad_thold: float = 0.0
    tts_voice: str = "af_heart"
    tts_speed: float = 1.0
    silence_timeout_s: float = 2.0
    push_enabled: bool = True
    tool_calls_enabled: bool = False
    # En minúsculas, como OpenClaw: una fila anterior a la 3.0 puede guardar "Main" (C-1).
    default_agent: Annotated[str, StringConstraints(to_lower=True)] | None = None
    allowed_agents: list[Annotated[str, StringConstraints(to_lower=True)]] | None = None
    # M20: el agente que el hogar asigna a quien habla por este dispositivo: el de su usuario si
    # es personal, el de lo común si es del hogar (`memberships.agent` / `homes.agent`).
    household_agent: Annotated[str, StringConstraints(to_lower=True)] | None = None
    # Los agentes propios de otras personas (`services/personal_agents.py`): ninguno vale, tampoco
    # con `allowed_agents` a None (todos).
    denied_agents: frozenset[str] = frozenset()
    # De los que no puede usar, los que podrá en cuanto Fogar acabe de comprobar (el suyo o ese): el rechazo dice «vuelve».
    waiting_agents: frozenset[str] = frozenset()

    model_config = ConfigDict(extra="allow")


# =====================================================================
# Gateway (Client <-> Gateway)
# =====================================================================


CREDENTIAL_MAX_LEN = 1024


# Una capacidad del dispositivo (M20): minúsculas, cifras, `_` y `-`; hasta 32 por dispositivo.
Capability = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
Capabilities = Annotated[list[Capability], Field(max_length=32)]


# Versión mayor del protocolo WebSocket cliente-gateway (docs/client-protocol.md). Sube solo si se
# quita algo o cambia lo que hace; lo nuevo se añade sin subirla.
PROTOCOL_VERSION: int = 5


class Handshake(BaseModel):
    """
    Configuración inicial que el cliente envía al Gateway al conectar por WebSocket. Define
    qué patas internas del ecosistema se deben encender.

    Credencial: `token`, la de cualquier aparato (5.0, #410): la clave de uno emparejado o el
    token de uno con sesión (`/auth/login`, M20); la misma que va en `Authorization: Bearer`. Abrir
    la sesión exige `conversations:write` (si no, cierre 4011).
    """

    # Con tope (como `conversation`): un valor enorme o un surrogate suelto ("\ud800") falla la
    # validación (cierre 4000) en vez de reventar al codificarlo (auditoría 3.0, D-5).
    token: Annotated[str, StringConstraints(max_length=CREDENTIAL_MAX_LEN)]
    # La versión la comprueba routes.py sobre el JSON crudo (cierre 4003) antes de validar.
    protocol: int | None = None
    input_mode: Literal["audio", "text"]
    output_mode: list[OutputMode]
    # Id de agente de OpenClaw, en minúsculas; None, "" o solo espacios → la cascada de
    # resolve_agent. Un id que OpenClaw no admite (`:`, espacios…) es 4000 (auditoría 3.0, C-2).
    agent: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, to_lower=True, pattern=f"^$|{AGENT_ID_PATTERN}"),
        ]
        | None
    ) = None
    # Id de una conversación del cliente o "new"; None → la conversación por defecto (M19).
    conversation: Annotated[str, StringConstraints(min_length=1, max_length=64)] | None = None
    # Lo que el aparato sabe hacer (pantalla, micrófono…; M20): se guarda y se enseña. Solo
    # `notices` decide algo, y en esta sesión (`NoticeSpeaker`). Sin el campo, se conservan las que ya tenía.
    capabilities: Capabilities | None = None

    model_config = ConfigDict(extra="allow")


_HA_VERSION_RE = re.compile(r"[\w.+-]{1,32}")


def ha_version_or_none(value: object) -> str | None:
    """Una versión de HA o de su integración, solo si parece una versión (`^[\\w.+-]{1,32}$`).

    Es cosmética y acaba en logs y en `fogar-gw status`: lo demás (saltos de línea, secuencias
    ANSI, otro tipo…) queda en None. La usan `HaHandshake` y el túnel `ha_ws_opened` (#462)."""
    return value if isinstance(value, str) and _HA_VERSION_RE.fullmatch(value) else None


class HaHandshake(BaseModel):
    """Primer mensaje de `/ws/ha` (#457), el puente de Home Assistant. Misma credencial y mismos
    límites que `Handshake`; abrirlo exige `homeassistant:bridge` (si no, cierre 4011). Los campos
    que no conoce se ignoran."""

    token: Annotated[str, StringConstraints(max_length=CREDENTIAL_MAX_LEN)]
    # La versión la comprueba `read_handshake` sobre el JSON crudo (cierre 4003) antes de validar.
    protocol: int | None = None
    # Cosméticas (logs y `fogar-gw status`): lo que no parece una versión (larga, otro tipo, saltos
    # de línea, ANSI…) queda en None sin rechazar el handshake; por eso `before`, antes del tipo.
    ha_version: Annotated[str | None, BeforeValidator(ha_version_or_none)] = None
    integration_version: Annotated[str | None, BeforeValidator(ha_version_or_none)] = None

    model_config = ConfigDict(extra="allow")


# =====================================================================
# Transcriber (Gateway <-> FogarTranscriber)
# =====================================================================


class TranscriberMessage(BaseModel):
    """A fogar-transcriber protocol 2 frame: "ready", "segment", "partial", "final",
    "status", "warning" or "error" ("flow_control" and unknown types are ignored)."""

    type: str
    protocol: int | None = None  # in "ready": must be 2
    text: str | None = None
    message: str | None = None  # human-readable text in warning/error: never logged
    code: str | None = None  # warning/error code: AUTH_FAILED, buffer_full, etc.
    session_id: str | None = None  # in "ready"
    state: str | None = None  # "busy"/"ok" in "status" (capacity, #143)
    reason: str | None = None  # in "status" busy and in "final" (endpointing, queue_full...)
    complete: bool | None = None  # False in a final that lost audio
    # `Any` and checked where used: an odd shape here must never fail a handshake or drop a final.
    config: Any = None  # in "ready": the active settings (`vocabulary_used`...)
    applied_replacements: Any = None  # in "final": ids of the rules that changed its text
