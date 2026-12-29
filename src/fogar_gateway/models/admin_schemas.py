"""
admin_schemas.py
~~~~~~~~~~~~~~~~
Schemas Pydantic para la API de administración /home/devices/*.

Separados de schemas.py (modelos runtime del bridge) para no mezclar
contratos internos con la interfaz HTTP de administración.
"""

import json
import unicodedata
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import Path, Query
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictStr,
    StringConstraints,
    model_validator,
)

from fogar_gateway.core.session_key import AGENT_ID_PATTERN
from fogar_gateway.db.models import ClientRecord
from fogar_gateway.models.schemas import CREDENTIAL_MAX_LEN, Capabilities, OutputMode
from fogar_gateway.services.authz import Level
from fogar_gateway.services.scopes import MEMBER, ClientType, Role, Scope

# Scopes pedidos o concedidos (#410): sin repetir de más; `write`/`admin` incluyen su `read`.
Scopes = Annotated[list[Scope], Field(max_length=8)]


# Tipos acotados solo para la ENTRADA (#217 / G-28). Los topes superiores evitan
# desbordes de entero en SQLite (OverflowError -> 500) y valores absurdos.
_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
_Text = Annotated[str, StringConstraints(min_length=1, max_length=200)]
# Solo para importar una clave existente (#293): "" no equivale a omitirla.
# Mismo tope que el handshake: una clave importada más larga no podría autenticarse nunca.
_ImportedKey = Annotated[str, StringConstraints(min_length=32, max_length=CREDENTIAL_MAX_LEN)]
# La regla de OpenClaw para un id de agente (core/session_key.py, AGENT_ID_PATTERN).
# En minúsculas, como lo usa OpenClaw (auditoría 3.0, C-1).
AgentName = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, pattern=AGENT_ID_PATTERN)
]
_VadThold = Annotated[float, Field(ge=0.0, le=1.0)]
_Speed = Annotated[float, Field(gt=0.0, le=10.0)]
_Seconds = Annotated[float, Field(gt=0.0, le=86_400.0)]

# Campos de PATCH que mapean a columnas NOT NULL: `null` explícito -> 422.
_NOT_NULL_UPDATE_FIELDS = (
    "name",
    "is_active",
    "stt_language",
    "stt_vad_thold",
    "tts_voice",
    "tts_speed",
    "silence_timeout_s",
    "push_enabled",
    "tool_calls_enabled",
    "scopes",
)


class ClientCreate(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    name: _Name
    client_key: _ImportedKey | None = None  # si se omite, se genera una aleatoria
    client_type: ClientType | None = None
    default_agent: AgentName | None = None
    allowed_agents: list[AgentName] | None = None
    # Pipeline config
    stt_language: _Text = "es"
    stt_vad_thold: _VadThold = 0.0
    tts_voice: _Text = "af_heart"
    tts_speed: _Speed = 1.0
    output_mode: list[OutputMode] | None = None
    silence_timeout_s: _Seconds = 2.0
    push_enabled: bool = True
    tool_calls_enabled: bool = False
    # 5.0 (#410): los permisos que se le conceden; sin ellos, `conversations:write`. Un aparato
    # del hogar llega como mucho a `home:read` y `home:control`, más `homeassistant:bridge` si es
    # de tipo `ha` (422 `scope_not_allowed`).
    scopes: Scopes | None = None


class ClientUpdate(BaseModel):
    """Todos los campos opcionales — PATCH semántico (exclude_unset).

    Un `null` explícito solo vale para los campos que admiten NULL en la BD
    (`client_type`, `default_agent`, `allowed_agents`, `output_mode`); en el resto es 422.
    """

    model_config = ConfigDict(allow_inf_nan=False)

    name: _Name | None = None
    is_active: bool | None = None
    client_type: ClientType | None = None
    default_agent: AgentName | None = None
    allowed_agents: list[AgentName] | None = None
    stt_language: _Text | None = None
    stt_vad_thold: _VadThold | None = None
    tts_voice: _Text | None = None
    tts_speed: _Speed | None = None
    output_mode: list[OutputMode] | None = None
    silence_timeout_s: _Seconds | None = None
    push_enabled: bool | None = None
    tool_calls_enabled: bool | None = None
    scopes: Scopes | None = None

    @model_validator(mode="after")
    def _reject_null_for_not_null_columns(self) -> "ClientUpdate":
        for field in _NOT_NULL_UPDATE_FIELDS:
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} no admite null")
        return self


class DeviceToolSpec(BaseModel):
    name: str
    confirm: bool
    level: Level  # el efectivo (suelo del gateway), no el declarado
    enabled: bool = True  # False = un admin la desactivó: ni se ofrece al agente ni se llama


class ToolSwitch(BaseModel):
    """`PUT /home/devices/{id}/tools/{tool}`: activar o desactivar una herramienta del aparato."""

    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


class FamilyAssign(BaseModel):
    """`PUT /home/tools/families/{family}`: el aparato del hogar que la tiene (null = libre)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    device_id: str | None = Field(max_length=64)


class DeviceTools(BaseModel):
    """Lo que el aparato ofrece al agente ahora (#480)."""

    family: str
    tools: list[DeviceToolSpec]
    online: bool


class ClientResponse(BaseModel):
    """Lectura de un cliente: nunca lleva la clave, solo su huella `key_fp` (#293)."""

    id: str
    name: str
    key_fp: str
    is_active: bool
    client_type: str | None
    default_agent: str | None
    allowed_agents: list[str] | None
    created_at: datetime
    # M20: de quién es (null = del hogar), qué sabe hacer y cuándo entró por última vez.
    user_id: str | None = None
    capabilities: list[str] | None = None
    last_seen_at: datetime | None = None
    scopes: list[str] = []  # guardados (#410): los que edita el PATCH
    effective_scopes: list[str] = []  # los que valen hoy, con el tope del rol de su persona (#614)
    # Pipeline config
    stt_language: str
    stt_vad_thold: float
    tts_voice: str
    tts_speed: float
    output_mode: list[str] | None
    silence_timeout_s: float
    push_enabled: bool
    tool_calls_enabled: bool
    # #473: si tiene ahora alguna conexión viva (`/ws/stream`, `/ws/ha` o `/events`) y desde
    # cuándo; de la memoria del gateway (`services/presence.py`), nunca de la BD.
    connected: bool = False
    connected_since: datetime | None = None
    # #480: solo en `GET /home/devices/{id}`; null = no ha declarado herramientas.
    tools: DeviceTools | None = None

    @classmethod
    def from_record(cls, r: ClientRecord) -> "ClientResponse":
        return cls(
            id=r.id,
            name=r.name,
            key_fp=r.key_hash[:8],  # = fingerprint_key(clave): los 8 primeros del SHA-256
            is_active=r.is_active,
            client_type=r.client_type,
            # Una fila de la 2.x puede tener "Main": se devuelve como la usa el gateway (C-1).
            default_agent=r.default_agent.lower() if r.default_agent else r.default_agent,
            allowed_agents=[a.lower() for a in json.loads(r.allowed_agents)]
            if r.allowed_agents else None,
            created_at=r.created_at,
            user_id=r.user_id,
            capabilities=json.loads(r.capabilities) if r.capabilities else None,
            last_seen_at=r.last_seen_at,
            scopes=_stored_scopes(r.scopes),
            stt_language=r.stt_language,
            stt_vad_thold=r.stt_vad_thold,
            tts_voice=r.tts_voice,
            tts_speed=r.tts_speed,
            output_mode=json.loads(r.output_mode) if r.output_mode else None,
            silence_timeout_s=r.silence_timeout_s,
            push_enabled=r.push_enabled,
            tool_calls_enabled=r.tool_calls_enabled,
        )


def _stored_scopes(raw: str) -> list[str]:
    """Para enseñar: una fila con JSON roto no concede nada (db_client tampoco)."""
    try:
        value = json.loads(raw)
    except ValueError:
        return []
    return sorted(str(v) for v in value) if isinstance(value, list) else []


class ClientWithKey(ClientResponse):
    """Respuesta de crear y rotar: la única vez que se ve la clave."""

    client_key: str

    @classmethod
    def from_record(cls, r: ClientRecord, key: str) -> "ClientWithKey":  # type: ignore[override]
        return cls(**ClientResponse.from_record(r).model_dump(), client_key=key)


# ---------------------------------------------------------------------------
# Emparejamiento (#317)
# ---------------------------------------------------------------------------


class PairingCreate(ClientCreate):
    """Plantilla del cliente que creará el código: los mismos campos que `ClientCreate`, con el
    nombre opcional (lo puede proponer el cliente) y sin clave (la genera el gateway)."""

    name: _Name | None = None  # type: ignore[assignment]
    client_key: None = None  # type: ignore[assignment]


# Aleatorio y opaco, creado y guardado por la instalación: con él, volver a entrar o a emparejarse
# reutiliza su aparato. No es una credencial, pero tampoco se enseña ni se apunta en ningún sitio.
InstallationId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{32,128}$")]


class PairRequest(BaseModel):
    """Lo que envía el cliente a `POST /pair`. La persona solo teclea `code`; el resto lo pone el
    cliente y solo se usa si la plantilla del administrador no lo fija."""

    code: Annotated[str, StringConstraints(max_length=32)]
    name: _Name | None = None
    client_type: ClientType | None = None
    output_mode: list[OutputMode] | None = None
    # Los que pide (#410); se concede lo pedido ∩ lo que aprobó el administrador en el código.
    # Sin la lista, lo aprobado.
    scopes: Scopes | None = None
    # Como en el login: con él, volver a emparejar el mismo aparato reutiliza su ficha.
    installation_id: InstallationId | None = None


# ---------------------------------------------------------------------------
# Sesión de usuario (M20)
# ---------------------------------------------------------------------------

AgentList = Annotated[list[AgentName], Field(max_length=100)]
Username = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
]
# Mínimo de 8: una contraseña la elige una persona; el límite de intentos hace el resto.
Password = Annotated[str, StringConstraints(min_length=8, max_length=1024)]


RoleId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Permissions = Annotated[list[Annotated[str, StringConstraints(max_length=64)]], Field(max_length=100)]


class RoleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: _Name
    permissions: Permissions


class RoleUpdate(BaseModel):
    """Solo lo que llega cambia. A uno de serie no se le cambia el nombre."""

    model_config = ConfigDict(extra="forbid")

    name: _Name | None = None
    permissions: Permissions | None = None


# Lo que puede usar un agente de Fogar (`closed_agents.GROUPS`). Nunca vacía: para OpenClaw sería «todo».
ToolGroups = Annotated[list[Literal["web", "tv", "home", "reminders"]], Field(min_length=1, max_length=4)]
ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class OwnAgent(BaseModel):
    """Un agente propio, cerrado, que crea Fogar en OpenClaw. `id` null = el nombre de usuario; `name`
    null = el de su persona; `model` null = el que OpenClaw tenga por defecto al crearlo."""

    model_config = ConfigDict(extra="forbid")

    id: AgentName | None = None
    name: _Name | None = None
    model: ModelName | None = None
    tools: ToolGroups | None = None  # null = todos


class AgentCreate(BaseModel):
    """Uno común, cerrado, que crea Fogar en OpenClaw."""

    model_config = ConfigDict(extra="forbid")

    id: AgentName
    name: _Name
    model: ModelName | None = None
    tools: ToolGroups | None = None


class AgentUpdate(BaseModel):
    """Solo lo que llega cambia; nada admite `null`."""

    model_config = ConfigDict(extra="forbid")

    name: _Name = ""
    model: ModelName = ""
    tools: ToolGroups = Field(default_factory=list)


class UserCreate(BaseModel):
    username: Username
    display_name: _Name
    password: Password
    role: Role = MEMBER
    role_id: RoleId | None = None  # un rol propio (`/home/roles`), con `role` `member`
    agent: AgentName | None = None
    # Quien da de alta elige siempre, nunca por descuido: esto (null = todos) o `own_agent`.
    allowed_agents: AgentList | None = None
    own_agent: OwnAgent | None = None

    @model_validator(mode="after")
    def _choose_one(self) -> "UserCreate":
        chosen = self.model_fields_set & {"agent", "allowed_agents"}
        if self.own_agent is None and "allowed_agents" not in chosen:
            raise ValueError("choose allowed_agents or own_agent")
        if self.own_agent is not None and chosen:
            raise ValueError("own_agent goes alone")
        return self


class UserUpdate(BaseModel):
    """Solo lo que llega cambia; `agent: null` vuelve al del hogar y `allowed_agents: null`, a todos."""

    model_config = ConfigDict(extra="forbid")

    display_name: _Name | None = None
    role: Role | None = None
    role_id: RoleId | None = None  # `null`: deja su rol propio y vuelve a `role`
    agent: AgentName | None = None
    allowed_agents: AgentList | None = None
    is_active: bool | None = None


# El id de un dispositivo (un UUID). Que exista y valga lo comprueba el gateway
# (services/notify_device.py).
NotifyClientId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class HomeUpdate(BaseModel):
    """`PATCH /home`: `agent: null` vuelve a la cascada de siempre; `notify_client_id`, el
    dispositivo de avisos del hogar (`null` lo quita); `timezone`, su zona horaria (nombre IANA; la
    comprueba la ruta; no se puede quitar)."""

    model_config = ConfigDict(extra="forbid")

    name: _Name | None = None
    agent: AgentName | None = None
    notify_client_id: NotifyClientId | None = None
    timezone: str | None = None


class MeUpdate(BaseModel):
    """`PATCH /auth/me`: el dispositivo de avisos de la persona (`null` lo quita)."""

    model_config = ConfigDict(extra="forbid")

    notify_client_id: NotifyClientId | None = None


class CurrentPassword(BaseModel):
    """El cuerpo de `DELETE /auth/devices/{id}` de otro aparato: la contraseña actual."""

    model_config = ConfigDict(extra="forbid")

    current_password: Annotated[str, StringConstraints(min_length=1, max_length=1024)]


class OwnPasswordSet(BaseModel):
    """`PUT /auth/me/password`. Sin la actual, la ruta contesta `current_password_required`."""

    model_config = ConfigDict(extra="forbid")

    current_password: Annotated[str, StringConstraints(min_length=1, max_length=1024)] | None = None
    new_password: Password


class PasswordSet(BaseModel):
    password: Password


class LoginRequest(BaseModel):
    """`POST /auth/login`: la cuenta y el dispositivo que inicia sesión (pasa a ser personal)."""

    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=1024)]
    device_name: _Name
    client_type: ClientType | None = None
    capabilities: Capabilities | None = None
    # Los que pide este aparato (#410); se concede lo pedido ∩ el tope del rol de la persona.
    # Sin la lista, `conversations:write`.
    scopes: Scopes | None = None
    installation_id: InstallationId | None = None
    # La que elige si `password` la puso otra persona (403 `password_change_required` sin ella). Si no,
    # no cuenta: un cliente que no la conoce entra como siempre.
    new_password: Password | None = None


# ---------------------------------------------------------------------------
# Conversaciones (M19)
# ---------------------------------------------------------------------------

# Parámetros de las rutas (FastAPI valida Path/Query, no un Field suelto).
ConversationIdPath = Annotated[str, Path(min_length=1, max_length=200)]
ClientIdFilter = Annotated[str | None, Query(min_length=1, max_length=200)]
# Mensajes de `GET /conversations/{id}/messages` (el tope de `chat.history` es 1000).
HistoryLimit = Annotated[int, Query(ge=1, le=1000)]
# `messages` de `GET /conversations/{id}`: los que se traen al abrirla (sin él, ninguno).
OpenMessages = Annotated[int | None, Query(ge=1, le=1000)]


# Un grupo de conversaciones es una `category` de OpenClaw (`SessionLabelString`: 1-512, contados
# como JavaScript, en UTF-16). Sin controles, formato (bidi, anchura cero), separadores de línea,
# surrogates, uso privado ni sin asignar. Se rechaza, nunca se limpia; el error no trae el nombre.
GROUP_NAME_MAX = 512
_GROUP_FORBIDDEN = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn"})


def group_name(value: str) -> str:
    name = value.strip()
    if not 1 <= len(name.encode("utf-16-le")) // 2 <= GROUP_NAME_MAX or any(
        unicodedata.category(c) in _GROUP_FORBIDDEN for c in name
    ):
        raise ValueError("invalid_group_name")
    return name


GroupName = Annotated[str, AfterValidator(group_name)]


class GroupCreate(BaseModel):
    """`POST /conversations/groups`: un grupo nuevo (vacío) en el catálogo de OpenClaw."""

    model_config = ConfigDict(extra="forbid")
    name: GroupName


class GroupRename(BaseModel):
    """`PATCH /conversations/groups/{name}`: su nombre nuevo."""

    model_config = ConfigDict(extra="forbid")
    name: GroupName


class GroupSet(BaseModel):
    """`PUT /conversations/{id}/group`: el grupo de la conversación; `null` la deja sin grupo.
    Obligatorio: un cuerpo vacío no quita el grupo por descuido."""

    model_config = ConfigDict(extra="forbid")
    group: GroupName | None


class ConversationGroups(BaseModel):
    """El catálogo de grupos de OpenClaw, en su orden (de todo el gateway de OpenClaw, no de
    cada persona)."""

    groups: list[str]


class ConversationCreate(BaseModel):
    """`POST /conversations`: una conversación nueva del usuario, de su dispositivo. Sin
    `agent`, el de la cascada (`default_agent` del dispositivo, `DEFAULT_AGENT`, el de OpenClaw)."""

    model_config = ConfigDict(extra="forbid")

    agent: AgentName | None = None
    # 5.0 (#412): el primer mensaje, enviado nada más crearla (su `message_id` en la respuesta).
    message: Annotated[str, StringConstraints(min_length=1)] | None = None
    # Quién dice ese primer mensaje en el aparato (como `speaker_role` de `MessageCreate`).
    speaker_role: StrictStr | None = None


class AttachmentIn(BaseModel):
    """A file of a message; what it really is and its limits: `services/attachments.py`."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(max_length=1024)]
    mime: str
    data: str = Field(repr=False)  # base64


class MessageCreate(BaseModel):
    """`POST /conversations/{id}/messages` (5.0, #412): `interrupt` es «enviar ahora». `text` may be
    missing or blank only with `attachments` (the route answers `empty_message` otherwise)."""

    model_config = ConfigDict(extra="forbid")

    text: str = ""
    attachments: list[AttachmentIn] = []
    interrupt: bool = False
    # 5c: voz para el turno que lo responde, solo para este aparato y por su /events.
    speak: bool = False
    # G2 (optional): the `dictation_id` of the `transcription` this message came from, so the
    # gateway pairs it without guessing. Opaque; one that is not this person's or has expired
    # just pairs nothing.
    dictation_id: Annotated[str, StringConstraints(min_length=1, max_length=64)] | None = None
    # Quién habla en el aparato, según el aparato (docs/client-protocol.md §4): "guest" | "member" |
    # "admin"; un texto desconocido es "guest". Lo decide `authz.model.speaker_role_of`.
    speaker_role: StrictStr | None = None


class CancelTurn(BaseModel):
    """`POST /conversations/{id}/cancel`: `turn_id` (el de /events y del estado al entrar) para
    solo ese turno; si ya no es el abierto, no se para nada (ni el siguiente pendiente)."""

    model_config = ConfigDict(extra="forbid")

    turn_id: Annotated[str, StringConstraints(min_length=1, max_length=64)] | None = None


class ConversationResponse(BaseModel):
    """Una conversación: sin texto (el título lo pone OpenClaw; null si no se sabe)."""

    id: str
    client_id: str
    client_name: str
    agent: str
    kind: str
    day: date | None
    created_at: datetime
    last_turn_at: datetime | None
    turn_count: int
    title: str | None = None
    group: str | None = None  # su `category` en OpenClaw; null = sin grupo o si no se sabe
    owner_user_id: str | None = None  # M20: null = del hogar; con valor, privada de ese usuario
    message_id: str | None = None  # 5.0: solo al crearla con `message`
    archived: bool = False  # fuera de la lista; se sigue pudiendo abrir
    deleting: bool = False  # se está eliminando, o quedó a medias: se lee, no se escribe


class ConversationLive(ConversationResponse):
    """`GET /conversations/{id}` (5.0, #412): su estado en vivo y `as_of`, el último id de
    `/events` que incluye (el cliente descarta los eventos con id ≤ `as_of`)."""

    turn: dict | None = None  # el turno en curso: turn_start de /events + `text` y `steps` que lleva
    pending: list[dict] = []  # sus mensajes pendientes (el `message` de /events)
    as_of: int


class ConversationAgents(BaseModel):
    """`GET /conversations/agents`: con qué agentes puede empezar quien llama una conversación
    y cuál tocaría sin elegir (None si el de la cascada no le está permitido)."""

    agents: list[str]
    default: str | None


class HistoryStep(BaseModel):
    """Un paso de una respuesta del historial (`history_messages`, 5.9/5.10)."""

    name: str | None
    state: Literal["done", "failed"]
    detail: str | None = None
    input: str | None = None
    output: str | None = None
    at: int = 0  # dónde va en el texto de la respuesta, en unidades UTF-16


class ConversationMessage(BaseModel):
    id: str | None = None  # el de OpenClaw (`__openclaw.id`), estable; 5.0
    role: Literal["user", "assistant"]
    text: str
    timestamp: datetime | None
    steps: list[HistoryStep] | None = None  # solo las respuestas del asistente; sin él se perdían
    attachments: list[dict] | None = None  # only a user message with files: {index, name, mime, size, …}


class ConversationMessages(BaseModel):
    conversation_id: str
    messages: list[ConversationMessage]
    has_more: bool


class ConversationOpened(ConversationLive):
    """`GET /conversations/{id}?messages=N`: además, lo dicho (como `ConversationMessages`),
    leído después de `as_of`."""

    messages: list[ConversationMessage]
    has_more: bool
