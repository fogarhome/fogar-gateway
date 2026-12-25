"""
role_routes.py
~~~~~~~~~~~~~~
Los roles del hogar: los tres de serie y los propios.

  GET    /home/roles       — los permisos que existen y los roles, con cuánta gente tiene cada uno
  POST   /home/roles       — uno propio
  PATCH  /home/roles/{id}  — sus permisos (y el nombre de uno propio); `admin` y `member` se ajustan
  DELETE /home/roles/{id}  — borra uno propio (409 `role_in_use` si alguien lo tiene); a `admin` y
                             `member` los deja como venían

Asignarlo es `PATCH /home/users/{id}` con `role_id`.

Reglas (la máquina se las salta): el de dueño no se cambia (422 `role_fixed`) y el de administrador
solo lo ajusta un dueño (403 `owner_only`); nadie cambia el rol que tiene (403 `own_role`), da un
permiso que no tiene (403 `permissions_not_yours`) ni toca un rol, o a su gente, que pueda más que él
(403 `beyond_you`). Cambiar un rol vale en la siguiente petición de quien lo tiene.
"""

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, status
from pydantic import BaseModel
from sqlmodel import Session, col, select

from fogar_gateway.api.deps import check, current_actor, gate, require_scope
from fogar_gateway.api.home_routes import Reach, beyond, close_client_events, deny
from fogar_gateway.db.database import get_engine, write_lock
from fogar_gateway.db.models import DEFAULT_HOME_ID, ClientRecord, MembershipRecord, RoleRecord
from fogar_gateway.models.admin_schemas import RoleCreate, RoleUpdate
from fogar_gateway.services.audit import add_audit
from fogar_gateway.services.authz import ACTIONS, Actor, Decision, Resource
from fogar_gateway.services.authz.permissions import PERMISSIONS, held, valid
from fogar_gateway.services.db_client import person_agents
from fogar_gateway.services.roles import adjusted, default_permissions, stored_permissions
from fogar_gateway.services.scopes import ADMIN, HOME_READ, MEMBER, OWNER

router = APIRouter(prefix="/home/roles", dependencies=[Depends(require_scope(HOME_READ))])

MAX_ROLES = 50
BUILTIN_NAMES = {OWNER: "Dueño", ADMIN: "Administrador", MEMBER: "Miembro"}
_WRITE = ACTIONS["home.roles.write"]


class RoleResponse(BaseModel):
    id: str  # `owner`, `admin` y `member` los de serie; uno propio, el suyo
    name: str
    builtin: bool
    adjusted: bool  # uno de serie que no está como venía
    permissions: list[str]
    people: int


def _ordered(permissions: frozenset[str]) -> list[str]:
    return [p.id for p in PERMISSIONS if p.id in permissions]


def _holders(session: Session, role_id: str) -> list[MembershipRecord]:
    query = select(MembershipRecord).where(MembershipRecord.home_id == DEFAULT_HOME_ID)
    if role_id in BUILTIN_NAMES:
        query = query.where(MembershipRecord.role == role_id, col(MembershipRecord.role_id).is_(None))
    else:
        query = query.where(MembershipRecord.role_id == role_id)
    return list(session.exec(query).all())


def _row(session: Session, role_id: str) -> RoleRecord | None:
    """Su fila; None = uno de serie sin ajustar. 404 si no existe."""
    if role_id in BUILTIN_NAMES:
        return adjusted(session, DEFAULT_HOME_ID, role_id)
    row = session.get(RoleRecord, role_id)
    if row is None or row.builtin is not None:
        raise HTTPException(status_code=404, detail="Role not found")
    return row


def _permissions(role_id: str, row: RoleRecord | None) -> frozenset[str]:
    return default_permissions(role_id) if row is None else stored_permissions(row)


def _view(session: Session, role_id: str) -> RoleResponse:
    row = _row(session, role_id)
    builtin = role_id in BUILTIN_NAMES
    return RoleResponse(
        id=role_id, name=BUILTIN_NAMES[role_id] if builtin else row.name if row else "",
        builtin=builtin, adjusted=builtin and row is not None,
        permissions=_ordered(_permissions(role_id, row)), people=len(_holders(session, role_id)),
    )


def _check_name(session: Session, name: str, role_id: str | None = None) -> None:
    taken = {n.casefold() for n in BUILTIN_NAMES.values()} | {
        r.name.casefold() for r in session.exec(select(RoleRecord)).all() if r.id != role_id
    }
    if name.casefold() in taken:
        raise HTTPException(status_code=409, detail="role_name_taken")


def _asked(permissions: list[str]) -> frozenset[str]:
    if not valid(permissions):
        raise HTTPException(status_code=422, detail="invalid_permissions")
    return frozenset(permissions)


@router.get("", dependencies=[gate("home.roles.read")])
def list_roles() -> dict[str, Any]:
    with Session(get_engine()) as session:
        custom = session.exec(
            select(RoleRecord.id).where(col(RoleRecord.builtin).is_(None)).order_by(col(RoleRecord.created_at))
        ).all()
        return {
            "permissions": [
                {"id": p.id, "group": p.group, "label": p.label, "hint": p.hint, "requires": p.requires}
                for p in PERMISSIONS
            ],
            "roles": [_view(session, role_id) for role_id in (*BUILTIN_NAMES, *custom)],
        }


@router.post("", response_model=RoleResponse, status_code=status.HTTP_201_CREATED)
def create_role(
    body: RoleCreate, decision: Decision = gate("home.roles.write"), actor: Actor = Depends(current_actor)
) -> RoleResponse:
    permissions = _asked(body.permissions)
    if not permissions <= held(actor):
        raise deny(actor, decision, "permissions_not_yours", "role", None)
    with Session(get_engine()) as session:
        write_lock(session)
        _check_name(session, body.name)
        if len(session.exec(select(RoleRecord.id)).all()) >= MAX_ROLES:
            raise HTTPException(status_code=409, detail="too_many_roles")
        row = RoleRecord(name=body.name, permissions=json.dumps(_ordered(permissions)))
        session.add(row)
        session.flush()
        role_id = row.id
        add_audit(session, actor, decision, resource_type="role", resource_id=role_id,
                  detail={"permissions_added": ",".join(_ordered(permissions))})
        session.commit()
        return _view(session, role_id)


def _change(actor: Actor, role_id: str, body: RoleUpdate | None) -> tuple[RoleResponse | None, list[str]]:
    """Cambia un rol o, sin `body`, lo borra (uno de serie vuelve a como venía). La vista y los aparatos
    de su gente, a los que cortar `/events`."""
    with Session(get_engine()) as session:
        row = _row(session, role_id)
        builtin = role_id in BUILTIN_NAMES
        if role_id == OWNER:
            raise HTTPException(status_code=422, detail="role_fixed")
        if builtin and body is not None and body.name is not None:
            raise HTTPException(status_code=422, detail="role_name_fixed")
        old = _permissions(role_id, row)
        if body is None:
            new = default_permissions(role_id) if builtin else old
        else:
            new = old if body.permissions is None else _asked(body.permissions)
        holders = _holders(session, role_id)
        # Un rol propio sin gente no toca a nadie; con ella, a cada uno le vale la regla de siempre.
        too_far = any(beyond(actor, Reach(m.role, m.role_id, _agents(m), old)) for m in holders)
        decision = check(actor, _WRITE, Resource(
            "person", None, owner=role_id == ADMIN, beyond=too_far or not old <= held(actor)
        ))
        if any(m.user_id == actor.user_id for m in holders):
            raise deny(actor, decision, "own_role", "role", role_id)
        if not new <= held(actor):
            raise deny(actor, decision, "permissions_not_yours", "role", role_id)
        # Uno de serie que queda como venía deja de estar ajustado.
        drop = body is None or (builtin and new == default_permissions(role_id))
        seen = {(m.user_id, m.allowed_agents) for m in holders}

        write_lock(session)
        session.expire_all()
        row = _row(session, role_id)
        holders = _holders(session, role_id)
        if _permissions(role_id, row) != old or {(m.user_id, m.allowed_agents) for m in holders} != seen:
            raise HTTPException(status_code=409, detail="role_changed")
        if body is None and not builtin and holders:
            raise HTTPException(status_code=409, detail="role_in_use")
        if drop:
            if row is not None:
                session.delete(row)
        elif row is None:
            row = RoleRecord(builtin=role_id, name=BUILTIN_NAMES[role_id], permissions=json.dumps(_ordered(new)))
        elif body is not None:
            if body.name is not None:
                _check_name(session, body.name, role_id)
                row.name = body.name
            row.permissions = json.dumps(_ordered(new))
        if not drop and row is not None:
            session.add(row)
        gone = old if body is None and not builtin else old - new
        delta = {
            "permissions_added": ",".join(_ordered(new - old)), "permissions_removed": ",".join(_ordered(gone)),
        }
        add_audit(session, actor, decision, resource_type="role", resource_id=role_id,
                  detail={k: v for k, v in delta.items() if v})
        people = [m.user_id for m in holders]
        session.commit()
        devices = list(session.exec(
            select(ClientRecord.id).where(col(ClientRecord.user_id).in_(people))
        ).all()) if new != old else []
        return None if body is None and not builtin else _view(session, role_id), devices


def _agents(m: MembershipRecord) -> list[str] | None:
    try:
        return person_agents(m)
    except ValueError:  # ilegible: ninguno, que es lo que concede
        return []


async def _apply(app: FastAPI, actor: Actor, role_id: str, body: RoleUpdate | None) -> RoleResponse | None:
    view, devices = await asyncio.to_thread(_change, actor, role_id, body)
    for device_id in devices:  # `/events` y los demás se rehacen con lo que puede ahora
        close_client_events(app, device_id)
    return view


@router.patch("/{role_id}", response_model=RoleResponse, dependencies=[gate("home.roles.write")])
async def update_role(
    role_id: str, body: RoleUpdate, request: Request, actor: Actor = Depends(current_actor)
) -> RoleResponse | None:
    return await _apply(request.app, actor, role_id, body)


@router.delete(
    "/{role_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[gate("home.roles.write")]
)
async def delete_role(role_id: str, request: Request, actor: Actor = Depends(current_actor)) -> None:
    await _apply(request.app, actor, role_id, None)
