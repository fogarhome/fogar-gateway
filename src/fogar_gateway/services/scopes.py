"""
scopes.py
~~~~~~~~~
Permisos por aparato (5.0, #410). Solo stdlib: lo usan la BD, los schemas y las rutas.

Cada aparato guarda los scopes que se le concedieron (`clients.scopes`, expandidos: `write`
incluye `read` y `admin` incluye `read` y `control`). Lo que vale en cada petición es lo guardado ∩ el tope de
hoy (`scope_cap`): el rol de su persona (un miembro, `conversations:*` y `home:control`) o, en un
aparato del hogar, como mucho `home:read` y `home:control` (más el puente de HA y hablar por los
aparatos si es de tipo `ha`). Así, bajar el rol a alguien recorta sus aparatos sin que inicien sesión otra vez.
"""

from collections.abc import Iterable
from typing import Final, Literal

# Roles de una persona en el hogar (`memberships.role`) y tipos de aparato, con sus constantes:
# ningún sitio compara contra una cadena suelta.
Role = Literal["owner", "admin", "member"]
OWNER: Final = "owner"
ADMIN: Final = "admin"
MEMBER: Final = "member"
ADMIN_ROLES = frozenset({OWNER, ADMIN})

# Etiqueta de aparato (`clients.client_type`). Solo se valida la ENTRADA (create/update/CLI); la
# respuesta sigue siendo `str` para no romper la lectura de filas antiguas con valores libres (#122).
ClientType = Literal["ha", "esp32", "web", "app", "screen"]
HA: Final = "ha"
SCREEN: Final = "screen"


Scope = Literal[
    "conversations:read",
    "conversations:write",
    "home:read",
    "home:admin",
    "home:control",
    "homeassistant:bridge",
    "home:announce",
    "tools:provide",
]

CONVERSATIONS_READ: Final = "conversations:read"
CONVERSATIONS_WRITE: Final = "conversations:write"
HOME_READ: Final = "home:read"
HOME_ADMIN: Final = "home:admin"
HOME_CONTROL: Final = "home:control"  # actuar sobre la casa (#464); `home:admin` lo incluye
HA_BRIDGE: Final = "homeassistant:bridge"  # el puente `/ws/ha` (#457); sin implicaciones
TOOLS_PROVIDE: Final = "tools:provide"  # ofrece herramientas al agente (#480); sin implicaciones
# Hablar por un aparato del hogar sin pasar por el agente (#471, el `notify` de Home Assistant):
# `POST /home/devices/{id}/say`. Sin implicaciones. De los aparatos del hogar, solo uno `ha`; de las
# personas, quien tenga el permiso `house.announce` (#617).
HOME_ANNOUNCE: Final = "home:announce"

ALL_SCOPES = frozenset(
    {
        CONVERSATIONS_READ,
        CONVERSATIONS_WRITE,
        HOME_READ,
        HOME_ADMIN,
        HOME_CONTROL,
        HA_BRIDGE,
        HOME_ANNOUNCE,
        TOOLS_PROVIDE,
    }
)
_IMPLIES: dict[str, frozenset[str]] = {
    CONVERSATIONS_WRITE: frozenset({CONVERSATIONS_READ}),
    HOME_ADMIN: frozenset({HOME_READ, HOME_CONTROL}),
}

# Lo que se concede si nadie pide nada (login sin `scopes`, plantilla o alta sin `scopes`).
DEFAULT_SCOPES = frozenset({CONVERSATIONS_READ, CONVERSATIONS_WRITE})
# Lo que se concede por defecto a un aparato de tipo `screen` al emparejarlo sin `scopes`.
SCREEN_PAIRING_SCOPES = DEFAULT_SCOPES | {TOOLS_PROVIDE}
# `home:admin` exige una persona detrás: un aparato del hogar (y su `/pair` público) nunca lo tiene.
HOUSEHOLD_CAP = frozenset(
    {CONVERSATIONS_READ, CONVERSATIONS_WRITE, HOME_READ, HOME_CONTROL, TOOLS_PROVIDE}
)
# De los aparatos del hogar, lo que solo tiene uno de tipo `ha`: el puente (#457) y hablar por los
# aparatos (#471).
HA_ONLY = frozenset({HA_BRIDGE, HOME_ANNOUNCE})
# Una persona nunca llega al puente de HA, ni siquiera owner o admin: es de un aparato del hogar.
_PERSON_MAX = ALL_SCOPES - {HA_BRIDGE}
_ROLE_CAP: dict[str, frozenset[str]] = {
    OWNER: _PERSON_MAX,
    ADMIN: _PERSON_MAX,
    MEMBER: DEFAULT_SCOPES | {HOME_CONTROL, TOOLS_PROVIDE},
}

SCOPE_NOT_ALLOWED = "scope_not_allowed"


def normalize_scopes(scopes: Iterable[str]) -> frozenset[str]:
    """Los scopes con lo que incluyen (`write` → `read`, `admin` → `read` y `control`); los
    desconocidos fuera."""
    out = {s for s in scopes if s in ALL_SCOPES}
    for s in list(out):
        out |= _IMPLIES.get(s, frozenset())
    return frozenset(out)


def household_cap(client_type: str | None) -> frozenset[str]:
    """El tope de un aparato del hogar: `HOUSEHOLD_CAP`, más el puente de HA y `home:announce` si
    es de tipo `ha`."""
    return HOUSEHOLD_CAP | HA_ONLY if client_type == HA else HOUSEHOLD_CAP


def scope_cap(user_id: str | None, role: str | None, client_type: str | None = None) -> frozenset[str]:
    """El tope de un aparato: del hogar (`user_id` None), `household_cap(client_type)`; personal,
    el de su rol (sin rol conocido, nada)."""
    if user_id is None:
        return household_cap(client_type)
    return _ROLE_CAP.get(role or "", frozenset())


def to_list(scopes: Iterable[str]) -> list[str]:
    """Orden estable para guardar y enseñar."""
    return sorted(scopes)
