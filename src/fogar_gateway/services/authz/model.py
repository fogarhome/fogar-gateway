"""Los tipos de la autorización (ADR 2026-12-04): quién actúa, qué acción, sobre qué y qué se decide.
Solo stdlib, `services/scopes` y `services/ha/rules` (puro): nunca importa de `api/`."""

from dataclasses import dataclass
from typing import Final, Literal, get_args

from fogar_gateway.services.ha.rules import HouseRules
from fogar_gateway.services.scopes import Role

Level = Literal["read", "operate", "sensitive", "manage"]
LEVELS: Final = get_args(Level)  # de menor a mayor privilegio

ActorKind = Literal["system", "person", "unknown"]
Channel = Literal["http", "ws", "sse", "v1", "agent", "ha_bridge", "cli"]
Effect = Literal["allow", "confirm", "deny"]
# Cerrado: el cable conserva los códigos de hoy; el motivo fino va a la auditoría.
DenyReason = Literal[
    "missing_scope",  # falta el scope del aparato (`home:admin` para sensitive/manage)
    "insufficient_role",
    "owner_required",
    "not_visible",
    "not_exposed",
    "entity_blocked",
    "house_rule",  # una regla de la casa se lo prohíbe a quien actúa
    "confirmation_required",
    "agent_ceiling",
    "policy_error",
    "agents_not_yours",  # da a una persona agentes que quien lo pide no tiene
    "own_agents",  # cambia su propia lista de agentes
    "own_role",  # cambia su propio rol
    "permissions_not_yours",  # da a un rol, una persona o un aparato algo que quien lo pide no puede
    "beyond_you",  # toca a una persona o un aparato que puede algo que quien lo pide no puede
    "others_credential",  # fija o recibe la contraseña o la llave de otra persona (`registry.CREDENTIAL`)
    "guest_speaker",  # un invitado del aparato (`Actor.speaker`): solo las herramientas de ese aparato
    "invalid_credential",  # solo la auditoría: una `X-Admin-Token` que no vale
    "rate_limited",  # solo la auditoría: la fila resumen de los deny descartados
    "burned_by_failures",  # audit only: an open pairing code burned by failed attempts at /pair (#340)
]
# Who speaks on a device, as the device says (`send.speaker_role`, docs/client-protocol.md §4): only
# "guest" takes anything away; "member" is the home's member role, as with no field.
SpeakerRole = Literal["guest", "member"]
Override = Literal["all_delicate", "blocked"]  # el ajuste de una entidad de HA
# `person`/`device`: tocar a un dueño o su aparato; `conversation`: quién la ve (`visible_to`).
ResourceType = Literal["ha_entity", "person", "device", "conversation"]


@dataclass(frozen=True)
class Actor:
    """Una identidad por petición. `unknown` (un aparato del hogar, sin persona) es `member`."""

    kind: ActorKind
    role: Role  # efectivo: owner | admin | member
    home_id: str | None  # None solo para system
    user_id: str | None
    device_id: str | None
    scopes: frozenset[str]  # efectivos del aparato
    channel: Channel
    trace_id: str  # el request_id de la petición o del turno
    agent_id: str | None = None
    run_id: str | None = None
    agents: frozenset[str] | None = None  # los que puede usar (`Client.agents`); None = todos
    # Los ids de las acciones que le permite un rol propio; None = lo que da `role`, por nivel.
    actions: frozenset[str] | None = None
    # Las reglas de la casa que le tocan (`services/roles.house_rules_of`); None = ninguna.
    rules: HouseRules | None = None
    # Quién habla en el aparato del turno, según el aparato (`speaker_role_of`); None = no lo dijo.
    speaker: SpeakerRole | None = None
    # Los aparatos de otros mensajes que pueden estar en el turno (`ChannelTurn.joined`).
    joined: frozenset[str] = frozenset()


def speaker_role_of(value: object, *, personal: bool) -> SpeakerRole | None:
    """El `speaker_role` de un mensaje, tal como cuenta: "guest" (o un texto desconocido: lo más
    restringido) en cualquier aparato, porque solo quita; "member" y "admin" solo en un aparato sin
    persona, y los dos son el rol Miembro del hogar (el admin de un aparato no lo es de la casa); en
    el de una persona manda su rol (None). Sin campo, None. ValueError si no es texto."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("speaker_role")
    if value in ("member", "admin"):
        return None if personal else "member"
    return "guest"


@dataclass(frozen=True)
class Action:
    """Una acción con id estable y su nivel. `read_only` distingue la lectura sensible (allow
    para admin/owner, solo auditada) del acto sensible (confirm)."""

    id: str
    level: Level
    read_only: bool = False


@dataclass(frozen=True)
class Resource:
    """Lo que `authorize` necesita saber del objeto, ya leído (es pura)."""

    type: ResourceType
    id: str | None = None
    exposed: bool | None = None  # ha_entity: `None` = HA no dio la lista
    override: Override | None = None  # ha_entity: el ajuste de un admin
    ruled_out: bool = False  # ha_entity: una regla de la casa se lo prohíbe a quien actúa
    # ha_entity: seguridad física (abrir una cerradura o el garaje, desarmar la alarma): nunca baja
    # de `sensitive`, diga lo que diga el catálogo (ADR §2.4, suelo no rebajable).
    security_floor: bool = False
    owner: bool | None = None  # person/device: es (o es el aparato de) un dueño, o se le da ese rol
    beyond: bool = False  # person/device: puede algo que quien actúa no puede
    # device: de qué persona es (su llave es la credencial de esa persona); None = del hogar. En un
    # `person`, la persona es `id`.
    person: str | None = None
    home_id: str | None = None  # conversation
    owner_user_id: str | None = None  # conversation: su dueño; None = del hogar
    agent: str | None = None  # conversation: su agente, en minúsculas


@dataclass(frozen=True)
class Decision:
    effect: Effect
    reason: DenyReason | None  # solo en deny
    level: Level
    action: str
