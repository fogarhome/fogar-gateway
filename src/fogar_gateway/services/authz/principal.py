"""Quién llama, tal como lo resuelve `api/deps.py` (M20). Viven aquí, y no en `api/`, para que la
autorización (`services/authz`, `services/ha/policy`) no importe nunca de la capa de rutas;
`api/deps.py` los reexporta."""

from dataclasses import dataclass

from fogar_gateway.db.models import MembershipRecord, UserRecord
from fogar_gateway.models.schemas import Client


@dataclass(frozen=True)
class Caller:
    """Quien llama con el token de un aparato. Uno del hogar no tiene persona (`user` y
    `membership` None)."""

    device: Client
    user: UserRecord | None = None
    membership: MembershipRecord | None = None


@dataclass(frozen=True)
class PersonalCaller(Caller):
    """Un aparato personal: siempre con su persona activa y su membresía (`/auth`)."""

    user: UserRecord
    membership: MembershipRecord


@dataclass(frozen=True)
class Machine:
    """La CLI o la recuperación con `ADMIN_TOKEN`, en la máquina del gateway."""


Principal = Machine | Caller
