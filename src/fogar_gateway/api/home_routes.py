"""
home_routes.py
~~~~~~~~~~~~~~
El hogar (5.0, #411; antes `/home`, `/home/users` y `/home/devices`): su ficha, sus
personas (M20) y sus aparatos. Leer exige `home:read`; todo lo que escribe, `home:admin` (la
máquina o el aparato personal de un dueño o administrador que lo pidió).

  GET    /home                        — nombre, agente de lo común y dispositivo de avisos
  PATCH  /home                        — los cambia (aviso: cualquier aparato activo del hogar; si
                                        no, 422 `invalid_notify_device`)
  GET    /home/users                  — personas, con el rol y el agente de cada una
  POST   /home/users                  — alta con contraseña provisional (la persona elige la suya al
                                        entrar) y con sus agentes (obligatorio decirlo)
  PATCH  /home/users/{id}             — nombre, rol, agente, agentes permitidos, activo
  PUT    /home/users/{id}/password    — contraseña provisional, solo la máquina (la recuperación de la
                                        CLI); nadie más, ni sobre la suya (403 `others_credential`)
  DELETE /home/users/{id}             — da de baja a la persona: no entra desde ya y a los 30 días se
                                        borran su cuenta, su agente propio, sus aparatos y sus chats
  POST   /home/users/{id}/recover     — la recupera antes de esa fecha (409 `too_late`)
  …      /home/roles                  — los roles (`api/role_routes.py`)
  GET    /home/devices[/{id}]         — aparatos (sin la clave: su huella `key_fp`), con sus scopes
                                        y si están conectados ahora (`connected`, #473)
  POST   /home/devices                — alta (la respuesta trae su `client_key`, la única vez)
  PATCH  /home/devices/{id}           — campos, scopes (uno del hogar hasta `home:read` y
                                        `home:control`, más `homeassistant:bridge` si es de
                                        tipo `ha`; a uno personal solo se le quitan)
  DELETE /home/devices/{id}           — lo retira (no lo borra) y corta sus sesiones (4200)
  POST   /home/devices/{id}/rotate-key — clave nueva; la de un aparato de otra persona, solo la máquina
                                        (403 `others_credential`)

Cada persona sale con su `effective_agent` (el suyo, el de lo común, `DEFAULT_AGENT`, el de
OpenClaw o `main`) y `agent_shared`: la atiende el mismo agente que a otra, así que su memoria es
común aunque las conversaciones sean privadas. La web lo avisa.

Reglas:
- **Siempre queda al menos un dueño activo:** no se borra, degrada ni desactiva al último (409
  `last_owner`).
- **Un administrador no toca a un dueño** ni da el rol de dueño (403 `owner_only`): solo un dueño o
  la máquina. Así un administrador no puede quedarse con el hogar. Tampoco sus dispositivos
  personales: ni editarlos, ni retirarlos, ni rotar su clave.
- **La contraseña y las llaves de una persona son suyas** (403 `others_credential`): nadie más las fija
  ni las recibe, tampoco un dueño; solo la máquina (`fogar-gw users reset-password`). La propia
  contraseña se cambia con la actual (`PUT /auth/me/password`). Quitar o desactivar su aparato, sí.
- **Nadie toca a quien puede algo que él no** (403 `beyond_you`), ni a la persona ni a sus aparatos ni a
  uno del hogar; solo un dueño quita a un administrador, y nadie cambia su propio rol (403 `own_role`).
- **Agentes** (`allowed_agents`): nadie da los que no tiene (403 `agents_not_yours`) ni cambia su
  propia lista (403 `own_agents`); un dueño los tiene todos.
- Desactivar o borrar a alguien cierra ya las sesiones vivas de sus aparatos (4200).
- A quien está de baja (`purge_at`) solo se le puede recuperar: lo demás es 409 `user_leaving`.
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, Literal, NamedTuple

from anyio import from_thread
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, func, select

from fogar_gateway.api import dictation_routes, openai_routes, system_routes, tools_routes
from fogar_gateway.api.deps import (
    check,
    current_actor,
    gate,
    require_scope,
    sees,
)
from fogar_gateway.core.config import settings
from fogar_gateway.db.database import get_db_session, get_engine, write_lock
from fogar_gateway.db.models import (
    DEFAULT_HOME_ID,
    ClientRecord,
    ConversationRecord,
    DeviceProfileRecord,
    DisabledToolRecord,
    HomeRecord,
    MembershipRecord,
    PersonalAgentRecord,
    RoleRecord,
    UserRecord,
)
from fogar_gateway.models.admin_schemas import (
    ClientCreate,
    ClientResponse,
    ClientUpdate,
    ClientWithKey,
    DeviceTools,
    DeviceToolSpec,
    FamilyAssign,
    HomeUpdate,
    PasswordSet,
    ToolSwitch,
    UserCreate,
    UserUpdate,
)
from fogar_gateway.services import departures, device_feed
from fogar_gateway.services.agent_setup import AgentSetup, NameTaken, UnknownModel
from fogar_gateway.services.audit import add_audit, audit, audit_sync, list_events
from fogar_gateway.services.auth import hash_key, hash_password, new_key
from fogar_gateway.services.authz import ACTIONS, Actor, Decision, Resource, safe_authorize
from fogar_gateway.services.authz.permissions import ALL, MEMBER_DEFAULT, held, of_role
from fogar_gateway.services.authz.registry import HOME_DEVICES_PERSONAL_READ, HOME_USERS_LIST
from fogar_gateway.services.automations import move_to_timezone
from fogar_gateway.services.db_client import effective_agents, effective_scopes, person_agents
from fogar_gateway.services.notify_device import (
    INVALID_NOTIFY_DEVICE,
    clear_notify_device,
    home_device_ok,
    shown_choice,
)
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from fogar_gateway.services.openclaw.closed_agents import ALL_GROUPS
from fogar_gateway.services.openclaw.failures import ORCHESTRATOR_ERROR
from fogar_gateway.services.personal_agents import (
    PENDING,
    AgentTaken,
    common_ids,
    foreign_and_waiting,
    id_for,
    of_others,
    of_person,
    reserve,
)
from fogar_gateway.services.reconnection import describe_error
from fogar_gateway.services.roles import custom_permissions, permissions_of
from fogar_gateway.services.schedule import is_timezone
from fogar_gateway.services.scopes import (
    ADMIN,
    ADMIN_ROLES,
    CONVERSATIONS_READ,
    CONVERSATIONS_WRITE,
    DEFAULT_SCOPES,
    HA,
    HA_BRIDGE,
    HA_ONLY,
    HOME_ANNOUNCE,
    HOME_CONTROL,
    HOME_READ,
    MEMBER,
    OWNER,
    SCOPE_NOT_ALLOWED,
    SCREEN,
    SCREEN_PAIRING_SCOPES,
    TOOLS_PROVIDE,
    household_cap,
    normalize_scopes,
    to_list,
)
from fogar_gateway.services.tools import store as tools_store
from fogar_gateway.services.tools.catalog import HOUSEHOLD_FAMILIES, TOOL_NAME, GatewayProvider

logger = logging.getLogger(__name__)

_ROTATE_KEY_ATTEMPTS = 3


def _scopes_delta(old: frozenset[str], new: frozenset[str]) -> dict[str, str]:
    """Lo que cambia en los scopes de un aparato, para la auditoría (solo nombres de scope)."""
    delta = {"scopes_added": ",".join(sorted(new - old)), "scopes_removed": ",".join(sorted(old - new))}
    return {k: v for k, v in delta.items() if v}

# Una competencia, un router (5.0, #411): leer es `home:read`; lo que escribe exige además
# `home:admin` (la acción `manage` de cada ruta: `gate("…")`, que pide ese scope y el rol).
router = APIRouter(prefix="/home", dependencies=[Depends(require_scope(HOME_READ))])


class OwnAgentState(BaseModel):
    id: str
    state: str  # pending | ready
    reason: str | None  # por qué está parado (`services/agent_setup.py`); null = en ello, o listo
    model: str | None


class UserResponse(BaseModel):
    id: str
    username: str
    display_name: str
    role: str
    role_id: str | None = None  # su rol propio (`/home/roles`); entonces `role` es `member`
    role_name: str | None = None  # solo en la lista: el nombre de su rol propio
    agent: str | None
    allowed_agents: list[str] | None  # null = todos
    is_active: bool
    created_at: datetime
    effective_agent: str | None = None  # solo en la lista
    agent_shared: bool | None = None  # solo en la lista
    own_agent: OwnAgentState | None = None  # el que Fogar creó para esta persona
    left_at: datetime | None = None  # de baja desde; null = no lo está
    purge_at: datetime | None = None  # de baja: cuándo se borra
    private_conversations: int | None = None  # de baja: las que se guardan
    must_change_password: str | None = None  # `at_login` | `from_device`: aún no ha elegido la suya


def _agents_of(m: MembershipRecord) -> list[str] | None:
    """Los agentes de la persona; una lista ilegible es ninguno, que es lo que concede: así se ve y
    se puede reparar."""
    try:
        return person_agents(m)
    except ValueError as e:
        logger.error("Persona %s: agentes ilegibles (%s); ninguno.", m.user_id, describe_error(e))
        return []


class Reach(NamedTuple):
    """Hasta dónde llega una persona o un aparato: con esto se decide si alguien puede tocarlo."""

    role: str | None
    role_id: str | None
    agents: list[str] | None  # None = todos
    permissions: frozenset[str] = frozenset()  # de una persona
    scopes: frozenset[str] = frozenset()  # de un aparato del hogar
    user_id: str | None = None  # la persona, o la de su aparato


def more_agents(actor: Actor, agents: list[str] | None) -> bool:
    """¿Hay en `agents` (None = todos) alguno que `actor` no puede usar?"""
    if actor.agents is None:
        return False
    return agents is None or not {a.lower() for a in agents} <= actor.agents


# Lo que hace de verdad un aparato del hogar con cada scope, que es más que abrir el canal: habla como
# un miembro (y el agente toca la casa por él), con `home:read` lee la casa y el estado, y el puente de
# Home Assistant la mueve entera. Uno que no esté aquí no lo da nadie con un rol propio.
_SCOPE_GIVES: dict[str, frozenset[str]] = {
    CONVERSATIONS_READ: frozenset({"chat"}),
    CONVERSATIONS_WRITE: MEMBER_DEFAULT,
    HOME_READ: frozenset({"house.view", "status"}),
    HOME_CONTROL: frozenset({"house.view", "house.control"}),
    TOOLS_PROVIDE: frozenset(),
    HA_BRIDGE: frozenset({"house.open"}),
    HOME_ANNOUNCE: frozenset({"house.announce"}),
}


def more_scopes(actor: Actor, scopes: frozenset[str]) -> bool:
    """¿Daría un aparato del hogar con `scopes` algo que `actor` no puede?"""
    mine = held(actor)
    return any(not _SCOPE_GIVES.get(s, ALL) <= mine for s in scopes)


def beyond(actor: Actor, reach: Reach) -> bool:
    # Nadie está por encima de sí mismo: que una regla de la casa le impida darla no le quita lo suyo.
    himself = reach.user_id is not None and reach.user_id == actor.user_id
    return (
        more_agents(actor, reach.agents)
        or not reach.permissions <= (of_role(actor) if himself else held(actor))
        or more_scopes(actor, reach.scopes)
    )


def _reach_of(session: Session, m: MembershipRecord) -> Reach:
    # Su agente propio no es poder de nadie más: quien tiene unos pocos agentes puede gestionar igual a
    # quien solo tiene el suyo.
    agents = _agents_of(m)
    if agents is not None:
        own = session.exec(select(PersonalAgentRecord.agent_id).where(PersonalAgentRecord.user_id == m.user_id)).all()
        agents = [a for a in agents if a.lower() not in own]
    return Reach(m.role, m.role_id, agents, permissions_of(session, m), user_id=m.user_id)


def deny(
    actor: Actor, decision: Decision,
    reason: Literal["agents_not_yours", "own_agents", "own_role", "permissions_not_yours", "beyond_you"],
    resource_type: str, resource_id: str | None,
) -> HTTPException:
    """El 403, apuntado como los de `check`. Sin la escritura tomada: el apunte va por otra conexión."""
    audit_sync(actor, replace(decision, effect="deny", reason=reason),
               resource_type=resource_type, resource_id=resource_id)
    return HTTPException(status_code=403, detail=reason)


def check_device_agents(
    actor: Actor, decision: Decision, agents: list[str] | None, resource_type: str, resource_id: str | None = None
) -> None:
    """403 si un aparato del hogar (o el código que lo creará) iba a poder más agentes que quien lo pide."""
    if more_agents(actor, agents):
        raise deny(actor, decision, "agents_not_yours", resource_type, resource_id)


def check_device_scopes(
    actor: Actor, decision: Decision, scopes: frozenset[str], resource_type: str, resource_id: str | None = None
) -> None:
    """Lo mismo con los scopes."""
    if more_scopes(actor, scopes):
        raise deny(actor, decision, "permissions_not_yours", resource_type, resource_id)


def with_creator_agents[C: ClientCreate](
    actor: Actor, decision: Decision, body: C, resource_type: str
) -> C:
    """Lo que alguien con agentes limitados da a un aparato nuevo: si no lo dice, los suyos (y el que
    le atiende, o el de lo común podría no estar entre ellos); si pide más, 403."""
    if actor.agents is not None and "allowed_agents" not in body.model_fields_set:
        with Session(get_engine()) as session:
            m = session.get(MembershipRecord, (actor.user_id, actor.home_id))
            mine = actor.agents - foreign_and_waiting(session, None)[0]  # el suyo propio no se hereda
        update: dict[str, Any] = {"allowed_agents": sorted(mine)}
        if body.default_agent is None and mine:
            own = (m.agent or "").lower() if m is not None else ""
            update["default_agent"] = own if own in mine else min(mine)
        body = body.model_copy(update=update)
    with Session(get_engine()) as session:
        _may_be_given(session, None, body.default_agent, body.allowed_agents)
    check_device_agents(actor, decision, body.allowed_agents, resource_type)
    default = SCREEN_PAIRING_SCOPES if body.client_type == SCREEN else DEFAULT_SCOPES
    check_device_scopes(
        actor, decision, normalize_scopes(body.scopes) if body.scopes is not None else default, resource_type
    )
    return body


def _check_person_agents(role: str, agent: str | None, allowed: list[str] | None) -> None:
    """422 si lo que queda no cuadra: un dueño no tiene límite; con «solo estos», el agente que la
    atiende es uno de ellos (sin elegirlo le tocaría el de lo común, que quizá no puede usar)."""
    if allowed is None:
        return
    if role == OWNER:
        raise HTTPException(status_code=422, detail="owner_has_all_agents")
    if allowed and agent is None:
        raise HTTPException(status_code=422, detail="agent_required")
    if agent is not None and agent.lower() not in allowed:
        raise HTTPException(status_code=422, detail="agent_not_allowed")


def _may_be_given(
    session: Session, user_id: str | None, agent: str | None, agents: list[str] | None = None,
    had: list[str] | None = None,
) -> None:
    """422 si `agent` o alguno de la lista es el propio de otra persona (`user_id` None = lo pide algo del
    hogar) o está eliminado. Uno eliminado puede seguir en la lista donde ya estaba (`had`), por si vuelve,
    pero nunca como el único."""
    foreign, gone = of_others(session, user_id), departures.leaving(session)
    wanted = {a.lower() for a in (agent, *(agents or ())) if a is not None}
    if wanted & foreign:
        raise HTTPException(status_code=422, detail="agent_is_personal")
    listed = {a.lower() for a in agents or ()}
    if (agent or "").lower() in gone or listed & gone - {a.lower() for a in had or ()} or (listed and listed <= gone):
        raise HTTPException(status_code=422, detail="agent_leaving")


def _agents_text(agents: list[str] | None) -> str:
    return "*" if agents is None else ",".join(sorted(agents))


def _view(session: Session, user: UserRecord, m: MembershipRecord) -> UserResponse:
    own = of_person(session, user.id, user.purge_at)
    return UserResponse(
        id=user.id, username=user.username, display_name=user.display_name, role=m.role,
        role_id=m.role_id, agent=m.agent, allowed_agents=_agents_of(m), is_active=user.is_active, created_at=user.created_at,
        must_change_password=user.must_change_password,
        left_at=user.purge_at and user.purge_at - departures.KEEP, purge_at=user.purge_at,
        private_conversations=None if user.purge_at is None else session.exec(
            select(func.count()).select_from(ConversationRecord).where(ConversationRecord.owner_user_id == user.id)
        ).one(),
        own_agent=None if own is None else OwnAgentState(
            id=own.agent_id, state=own.state, reason=own.reason, model=own.model),
    )


def _only_its_own(session: Session, m: MembershipRecord) -> None:
    """422 si a quien tiene un agente propio, sin terminal, se le daría además uno que no creó Fogar: «sin
    terminal» vale para todos los suyos. El propio sigue siendo el que le atiende."""
    own = of_person(session, m.user_id)
    if own is None:
        return
    agents = _agents_of(m)  # None = todos, y un dueño los tiene siempre
    if (
        agents is None or m.agent != own.agent_id or own.agent_id not in agents
        or not set(agents) - {own.agent_id} <= common_ids(session)
    ):
        raise HTTPException(status_code=422, detail="own_agent_only")


def _fallback_agent(home: HomeRecord | None, gateway_info: Any) -> str:
    """El agente de quien no tiene uno propio: el de lo común y, si no, la cascada de siempre."""
    default = gateway_info.default_agent_id if gateway_info is not None else None
    return (
        (home.agent if home is not None else None)
        or settings.DEFAULT_AGENT
        or default
        or "main"
    ).lower()


def _get(session: Session, user_id: str, *, leaving: bool = False) -> tuple[UserRecord, MembershipRecord]:
    """409 `user_leaving` si está de baja, salvo para recuperarla: reactivarla sin más la borraría igual."""
    user = session.get(UserRecord, user_id)
    membership = session.get(MembershipRecord, (user_id, DEFAULT_HOME_ID))
    if user is None or membership is None:
        raise HTTPException(status_code=404, detail="User not found")
    if user.purge_at is not None and not leaving:
        raise HTTPException(status_code=409, detail="user_leaving")
    return user, membership


def _lock_if_same[T](session: Session, seen: T, read: Callable[[], T], detail: str) -> None:
    """Toma la escritura; 409 `detail` si lo que se miró para decidir (`seen`) cambió entre medias.
    Después de decidir, nunca antes: un deny se apunta por otra conexión."""
    write_lock(session)
    session.expire_all()
    if read() != seen:
        raise HTTPException(status_code=409, detail=detail)


def _lock_person(session: Session, user_id: str, seen: Reach, *, leaving: bool = False) -> None:
    _lock_if_same(
        session, seen, lambda: _reach_of(session, _get(session, user_id, leaving=leaving)[1]), "user_changed"
    )


def _other_active_owners(session: Session, user_id: str) -> int:
    rows = session.exec(
        select(MembershipRecord, UserRecord)
        .join(UserRecord, col(UserRecord.id) == col(MembershipRecord.user_id))
        .where(
            MembershipRecord.home_id == DEFAULT_HOME_ID,
            MembershipRecord.role == OWNER,
            col(UserRecord.is_active).is_(True),
            MembershipRecord.user_id != user_id,
        )
    ).all()
    return len(rows)


def _keep_an_owner(session: Session, user: UserRecord, m: MembershipRecord) -> None:
    """Para quitarle a `user` la condición de dueño activo: 409 si es el último."""
    if m.role == OWNER and user.is_active and _other_active_owners(session, user.id) == 0:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="last_owner")


def _device_ids(session: Session, user_id: str) -> list[str]:
    return list(session.exec(select(ClientRecord.id).where(ClientRecord.user_id == user_id)).all())


# Personas y roles: una lectura sensible (admin/owner); un aparato del hogar con `home:read` no
# las ve (el desconocido es member).
@router.get(
    "/users", response_model=list[UserResponse], dependencies=[gate(HOME_USERS_LIST)]
)
def list_users(request: Request) -> list[UserResponse]:
    with Session(get_engine()) as session:
        rows = session.exec(
            select(UserRecord, MembershipRecord)
            .join(MembershipRecord, col(MembershipRecord.user_id) == col(UserRecord.id))
            .where(MembershipRecord.home_id == DEFAULT_HOME_ID)
            .order_by(col(UserRecord.created_at))
        ).all()
        home = session.get(HomeRecord, DEFAULT_HOME_ID)
        names = {r.id: r.name for r in session.exec(select(RoleRecord)).all()}
        views = [_view(session, u, m) for u, m in rows]
    fallback = _fallback_agent(home, request.app.state.openclaw.gateway_info)
    effective = [(m.agent or fallback).lower() for _, m in rows]
    present = [a for (u, _), a in zip(rows, effective, strict=True) if u.purge_at is None]
    for view, agent in zip(views, effective, strict=True):
        view.effective_agent = agent
        view.role_name = names.get(view.role_id or "")
        view.agent_shared = view.purge_at is None and present.count(agent) > 1
    return views


@router.post(
    "/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED,
    dependencies=[gate("home.users.create")],
)
async def create_user(
    body: UserCreate, request: Request, actor: Actor = Depends(current_actor)
) -> UserResponse:
    """Con `own_agent`, la persona queda dada de alta y su agente `pending`: se crea en OpenClaw aparte
    (`services/agent_setup.py`) y hasta que esté `ready` no puede hablar."""
    if body.own_agent is None:
        return await asyncio.to_thread(_create, body, actor)
    # Antes de preguntar a OpenClaw: sin el permiso, ni saber qué nombres o modelos tiene.
    await asyncio.to_thread(_may_create_agent, body, actor)
    agent_id = (body.own_agent.id or await asyncio.to_thread(_free_id, body.username)).lower()
    setup = request.app.state.agent_setup
    try:
        free = await setup.check_new(agent_id, body.own_agent.model)
    except NameTaken:
        raise HTTPException(status_code=409, detail="agent_name_taken") from None
    except UnknownModel:
        raise HTTPException(status_code=422, detail="model_not_found") from None
    view = await asyncio.to_thread(_create, body, actor, agent_id, free)
    setup.poke()
    return view


def _free_id(username: str) -> str:
    with Session(get_engine()) as session:
        return id_for(session, username)


def _may_create_agent(body: UserCreate, actor: Actor) -> None:
    """Crear un agente en OpenClaw al dar de alta pide lo mismo que dárselo a quien ya existe."""
    check(actor, ACTIONS["home.users.agent.create"], Resource("person", None, owner=body.role == OWNER))


def _create(body: UserCreate, actor: Actor, own: str | None = None, free: bool = False) -> UserResponse:
    # Dar el rol de dueño: solo un dueño o la máquina (`owner_required`, 403 `owner_only`).
    decision = check(
        actor, ACTIONS["home.users.create"], Resource("person", None, owner=body.role == OWNER)
    )
    if own is not None:
        _may_create_agent(body, actor)
    agent, allowed = (own, [own]) if own is not None else (body.agent, body.allowed_agents)
    _check_person_agents(body.role, agent, allowed)
    if own is None and more_agents(actor, allowed):
        raise deny(actor, decision, "agents_not_yours", "person", None)
    with Session(get_engine()) as session:
        given = _role_given(session, actor, decision, body.role, body.role_id, None)
    password_hash = hash_password(body.password)
    with Session(get_engine()) as session:
        write_lock(session)
        _same_role(session, body.role, body.role_id, given)
        if own is None:
            _may_be_given(session, None, agent, allowed)
        user = UserRecord(
            username=body.username, display_name=body.display_name, password_hash=password_hash,
            must_change_password="at_login",  # la pone quien la da de alta: ella elige la suya al entrar
        )
        session.add(user)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            raise HTTPException(status_code=409, detail="username_taken") from None
        if own is not None:
            model = body.own_agent.model if body.own_agent else None
            tools = (body.own_agent and body.own_agent.tools) or ALL_GROUPS
            try:
                reserve(session, own, user.id, model, free=free, tools=tools,
                        name=body.own_agent.name if body.own_agent else None)
            except AgentTaken:
                session.rollback()
                raise HTTPException(status_code=409, detail="agent_name_taken") from None
        membership = MembershipRecord(
            user_id=user.id, home_id=DEFAULT_HOME_ID, role=body.role, role_id=body.role_id, agent=agent,
            allowed_agents=None if allowed is None else json.dumps(allowed),
        )
        session.add(membership)
        add_audit(session, actor, decision, resource_type="person", resource_id=user.id,
                  detail={"role": body.role, "role_id": body.role_id, "agents": _agents_text(allowed)})
        session.commit()
        session.refresh(user)
        session.refresh(membership)
        return _view(session, user, membership)


def _role_permissions(session: Session, role: str, role_id: str | None) -> frozenset[str]:
    """Los del rol que se va a dar; 422 si no existe."""
    if role_id is not None and (role != MEMBER or session.get(RoleRecord, role_id) is None):
        raise HTTPException(status_code=422, detail="role_conflict" if role != MEMBER else "role_not_found")
    return permissions_of(session, MembershipRecord(
        user_id="", home_id=DEFAULT_HOME_ID, role=role, role_id=role_id,  # type: ignore[arg-type]
    ))


def _role_given(
    session: Session, actor: Actor, decision: Decision, role: str, role_id: str | None, user_id: str | None
) -> frozenset[str]:
    """Los permisos del rol que `actor` da a una persona (`user_id` None = una nueva), si puede: solo con
    permisos que ya tenga y, si no es dar de alta a un miembro, con el de asignar roles."""
    permissions = _role_permissions(session, role, role_id)
    if user_id is not None or (role, role_id) != (MEMBER, None):
        check(actor, ACTIONS["home.roles.assign"],
              Resource("person", user_id, owner=role == OWNER))
    if not permissions <= held(actor):
        raise deny(actor, decision, "permissions_not_yours", "person", user_id)
    return permissions


def _same_role(session: Session, role: str, role_id: str | None, given: frozenset[str]) -> None:
    """Con la escritura tomada: 409 si el rol que se da cambió desde que se miró."""
    if _role_permissions(session, role, role_id) != given:
        raise HTTPException(status_code=409, detail="role_changed")


def _update(
    user_id: str, body: UserUpdate, actor: Actor
) -> tuple[UserResponse, list[str], bool, list[str]]:
    """La vista, los aparatos a cortar y los que se retiran: todo lo vivo si se desactiva a la persona
    (y sus aparatos personales se retiran, también al reactivarla, por si se desactivó antes de que
    esto existiera: sus llaves de antes no vuelven a valer);
    solo `/events` y `/home/ha/stream` (que se rehacen con los permisos de ahora) si cambia su rol o
    sus agentes (una sesión abierta con un agente que pierde la cierra su revalidación, 4020)."""
    patch = body.model_dump(exclude_unset=True)
    if any(v is None for k, v in patch.items() if k not in ("agent", "allowed_agents", "role_id")):
        raise HTTPException(status_code=422, detail="null_not_allowed")
    with Session(get_engine()) as session:
        user, m = _get(session, user_id)
        seen = _reach_of(session, m)
        role = patch.get("role", m.role)
        # Repetir el `role` que ya tiene no le quita su rol propio: para eso, `role_id: null`.
        role_id = patch.get("role_id", m.role_id if role == m.role else None)
        if role_id is not None and "role" not in patch:
            role = MEMBER
        if role_id is not None and role != MEMBER:
            raise HTTPException(status_code=422, detail="role_conflict")
        role_changed = (role, role_id) != (m.role, m.role_id)
        own_role = actor.user_id == user_id and role_changed
        # Un admin nombra a otro, pero solo un dueño lo quita.
        removes_admin = m.role == ADMIN and (role != ADMIN or patch.get("is_active") is False)
        decision = check(
            actor, ACTIONS["home.users.update"],
            Resource("person", user_id, owner=OWNER in (m.role, role) or (removes_admin and not own_role),
                     beyond=beyond(actor, seen)),
        )
        if own_role:
            raise deny(actor, decision, "own_role", "person", user_id)
        given = _role_given(session, actor, decision, role, role_id, user_id) if role_changed else None
        # Releída con la escritura tomada (como `update_client`): otro cambio entre medias no se pisa
        # ni se valida contra una lista vieja. Si cambió su rol o sus agentes, ya no vale lo decidido.
        _lock_person(session, user_id, seen)
        if given is not None:
            _same_role(session, role, role_id, given)
        _may_be_given(session, user_id, patch.get("agent"), patch.get("allowed_agents"), _agents_of(m))
        loses_owner = role != OWNER or patch.get("is_active") is False
        if loses_owner:
            _keep_an_owner(session, user, m)
        if "display_name" in patch:
            user.display_name = patch["display_name"]
        revived = patch.get("is_active") is True and not user.is_active
        if "is_active" in patch:
            user.is_active = patch["is_active"]
        # Un dueño los tenía todos: al dejar de serlo se eligen, como al dar de alta.
        if role_changed and m.role == OWNER and "allowed_agents" not in patch:
            raise HTTPException(status_code=422, detail="choose_agents")
        delta: dict[str, Any] = {}
        if role_changed:
            delta = {"was_role": m.role, "role": role, "was_role_id": m.role_id, "role_id": role_id}
        had = _agents_of(m)
        agents_changed = "allowed_agents" in patch and patch["allowed_agents"] != had
        if agents_changed:
            own = actor.user_id == user_id
            if own or more_agents(actor, patch["allowed_agents"]):
                session.rollback()
                raise deny(actor, decision, "own_agents" if own else "agents_not_yours", "person", user_id)
            delta |= {"was_agents": _agents_text(had), "agents": _agents_text(patch["allowed_agents"])}
        if "is_active" in patch:
            delta["active"] = patch["is_active"]
        m.role, m.role_id = role, role_id
        if "agent" in patch:
            m.agent = patch["agent"]
        if "allowed_agents" in patch:
            _check_person_agents(m.role, m.agent, patch["allowed_agents"])
            agents = patch["allowed_agents"]
            m.allowed_agents = None if agents is None else json.dumps(agents)
        elif "agent" in patch or role_changed:
            _check_person_agents(m.role, m.agent, _agents_of(m))
        if {"agent", "allowed_agents"} & set(patch) or role_changed:
            _only_its_own(session, m)
        deactivated = patch.get("is_active") is False
        retired = _retire_devices_of(session, user_id) if deactivated or revived else []
        session.add(user)
        session.add(m)
        add_audit(session, actor, decision, resource_type="person", resource_id=user_id, detail=delta)
        session.commit()
        session.refresh(user)
        session.refresh(m)
        cut = _device_ids(session, user_id) if deactivated or role_changed or agents_changed else []
        return _view(session, user, m), cut, deactivated, retired


def _retire_devices_of(session: Session, user_id: str) -> list[str]:
    """Retira, en la transacción de quien llama, los aparatos personales sin retirar de la persona. Como
    al cerrar sesión (`keep`): conservan su sitio de avisos y sus herramientas, que vuelven si la
    persona entra otra vez desde la misma instalación."""
    recs = session.exec(select(ClientRecord).where(
        ClientRecord.user_id == user_id, ClientRecord.retired_at.is_(None),  # type: ignore[union-attr]
    )).all()
    for rec in recs:
        retire_client(session, rec, keep=True, commit=False)
    return [rec.id for rec in recs]


@router.patch(
    "/users/{user_id}", response_model=UserResponse, dependencies=[gate("home.users.update")]
)
async def update_user(
    user_id: str, body: UserUpdate, request: Request, actor: Actor = Depends(current_actor)
) -> UserResponse:
    view, cut, deactivated, retired = await asyncio.to_thread(_update, user_id, body, actor)
    for device_id in cut:
        if device_id not in retired:
            (close_client_sessions if deactivated else close_client_events)(request.app, device_id)
    for device_id in retired:
        device_retired(request.app, device_id, personal=True, keep=True)
    if deactivated:
        forget_dictations(request.app, user_id=user_id)
    return view


@router.put(
    "/users/{user_id}/password", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[gate("home.users.password.set")],
)
def set_password(
    user_id: str, body: PasswordSet, request: Request, actor: Actor = Depends(current_actor)
) -> None:
    """La recuperación, solo la máquina: una provisional y el freno de intentos a cero. Las sesiones
    abiertas siguen hasta que la persona elija la suya (`/auth/login` o `PUT /auth/me/password`): entonces
    se cierran las demás."""
    password_hash = hash_password(body.password)
    with Session(get_engine()) as session:
        user, m = _get(session, user_id)
        seen = _reach_of(session, m)
        decision = check(
            actor, ACTIONS["home.users.password.set"],
            Resource("person", user_id, owner=m.role == OWNER, beyond=beyond(actor, seen)),
        )
        _lock_person(session, user_id, seen)
        user.password_hash = password_hash
        # Solo la pone la máquina (`others_credential`): provisional, la persona elige la suya.
        user.must_change_password = "at_login"
        user.failed_logins, user.login_blocked_until = 0, None
        session.add(user)
        add_audit(session, actor, decision, resource_type="person", resource_id=user_id)
        session.commit()
        request.app.state.login_limiter.succeeded(f"user:{user.username}")


def _for_leaving(session: Session, user_id: str, actor: Actor, action: str) -> tuple[UserRecord, MembershipRecord, Decision]:
    """La persona, si `actor` puede darla de baja o recuperarla, con la escritura tomada."""
    user, m = _get(session, user_id, leaving=True)
    seen = _reach_of(session, m)
    decision = check(
        actor, ACTIONS[action],  # a un admin también lo quita solo un dueño
        Resource("person", user_id, owner=m.role in ADMIN_ROLES, beyond=beyond(actor, seen)),
    )
    _lock_person(session, user_id, seen, leaving=True)
    return user, m, decision


def _leave(user_id: str, actor: Actor) -> tuple[list[str], list[str]] | None:
    """La da de baja; devuelve (todos sus aparatos, los que no estaban retirados). None: ya lo estaba."""
    with Session(get_engine()) as session:
        user, m, decision = _for_leaving(session, user_id, actor, "home.users.delete")
        if user.purge_at is not None:
            return None  # repetirlo no alarga ni acorta el plazo
        _keep_an_owner(session, user, m)
        user.is_active, user.purge_at = False, departures.now() + departures.KEEP
        own = of_person(session, user_id)
        if own is not None:
            departures.leave(own, user.purge_at)
            session.add(own)
        live = _retire_devices_of(session, user_id)
        for device_id in live:  # los avisos de la casa no se quedan 30 días en un aparato que nadie usa
            clear_notify_device(session, device_id)
        session.add(user)
        add_audit(session, actor, decision, resource_type="person", resource_id=user_id,
                  detail={"was_role": m.role, "was_role_id": m.role_id})
        session.commit()
        return _device_ids(session, user_id), live


@router.delete(
    "/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[gate("home.users.delete")],
)
async def delete_user(
    user_id: str, request: Request, actor: Actor = Depends(current_actor)
) -> None:
    """La baja (`services/departures.py`): el acceso se corta ya, esté OpenClaw o no."""
    app = request.app
    left = await asyncio.to_thread(_leave, user_id, actor)
    if left is None:
        return
    devices, live = left
    for device_id in devices:
        if device_id in live:
            device_retired(app, device_id, personal=True, keep=True)
        else:
            close_client_sessions(app, device_id)
    forget_dictations(app, user_id=user_id)
    app.state.agent_setup.poke()
    await departures.stop_turns(
        app.state.channel_hub, app.state.approvals, lambda c: c.owner_user_id == user_id, frozenset(devices)
    )


def _recover(user_id: str, actor: Actor) -> UserResponse:
    with Session(get_engine()) as session:
        user, m, decision = _for_leaving(session, user_id, actor, "home.users.recover")
        if user.purge_at is None:
            return _view(session, user, m)
        if departures.now() >= user.purge_at:
            raise HTTPException(status_code=409, detail="too_late")
        own = of_person(session, user_id, user.purge_at)
        if own is not None:
            departures.come_back(own)
            session.add(own)
        user.is_active, user.purge_at = True, None
        session.add(user)
        add_audit(session, actor, decision, resource_type="person", resource_id=user_id)
        session.commit()
        return _view(session, user, m)


@router.post(
    "/users/{user_id}/recover", response_model=UserResponse, dependencies=[gate("home.users.recover")]
)
async def recover_user(
    user_id: str, request: Request, actor: Actor = Depends(current_actor)
) -> UserResponse:
    """Deshace la baja antes de que venza. Sus aparatos siguen retirados: tiene que volver a entrar."""
    view = await asyncio.to_thread(_recover, user_id, actor)
    request.app.state.agent_setup.poke()
    return view


@router.get("/users/agent-models", dependencies=[gate("home.users.agent.models")])
async def get_agent_models(request: Request) -> dict[str, Any]:
    """Los modelos que este OpenClaw ya usa, para el agente propio de una persona nueva."""
    try:
        return await request.app.state.agent_setup.models()
    except OrchestratorRequestError as e:
        code = str(e)  # estable
        raise HTTPException(502 if code == ORCHESTRATOR_ERROR else 503, code) from None


def _retry_agent(user_id: str, actor: Actor, setup: AgentSetup) -> UserResponse:
    with Session(get_engine()) as session:
        user, m = _get(session, user_id)
        seen = _reach_of(session, m)
        decision = check(
            actor, ACTIONS["home.users.agent.retry"],
            Resource("person", user_id, owner=m.role == OWNER, beyond=beyond(actor, seen)),
        )
        _lock_person(session, user_id, seen)
        own = of_person(session, user_id)
        if own is None:
            raise HTTPException(status_code=404, detail="no_own_agent")
        was = own.reason
        if own.state == PENDING:
            setup.close(own.agent_id)
            own.reason = None
            session.add(own)
        add_audit(session, actor, decision, resource_type="agent", resource_id=own.agent_id, outcome=was)
        session.commit()
        return _view(session, user, m)


@router.post(
    "/users/{user_id}/agent/retry", response_model=UserResponse, status_code=status.HTTP_202_ACCEPTED,
    dependencies=[gate("home.users.agent.retry")],
)
async def retry_agent(
    user_id: str, request: Request, actor: Actor = Depends(current_actor)
) -> UserResponse:
    """Vuelve a intentar crear su agente propio o, si alguien lo abrió en OpenClaw, lo vuelve a cerrar."""
    setup = request.app.state.agent_setup
    view = await asyncio.to_thread(_retry_agent, user_id, actor, setup)
    setup.poke()
    return view


# ── El hogar ──────────────────────────────────────────────────────────────────

class HomeResponse(BaseModel):
    id: str
    name: str
    agent: str | None  # el de lo común; null = la cascada de siempre
    notify_client_id: str | None = None  # el dispositivo de avisos; null = ninguno (#407)
    timezone: str | None = None  # nombre IANA; null = sin elegir


def _home_view(session: Session, home: HomeRecord) -> HomeResponse:
    return HomeResponse(
        id=home.id, name=home.name, agent=home.agent,
        notify_client_id=shown_choice(session, home.notify_client_id),
        timezone=home.timezone,
    )


@router.get(
    "", response_model=HomeResponse, dependencies=[gate("home.read")]
)
def get_home() -> HomeResponse:
    with Session(get_engine()) as session:
        home = session.get(HomeRecord, DEFAULT_HOME_ID)
        if home is None:
            raise HTTPException(status_code=404, detail="Home not found")
        return _home_view(session, home)


@router.patch("", response_model=HomeResponse)
def update_home(
    request: Request,
    body: HomeUpdate,
    decision: Decision = gate("home.update"),
    actor: Actor = Depends(current_actor),
) -> HomeResponse:
    patch = body.model_dump(exclude_unset=True)
    # Elegida una zona, se cambia por otra pero no se quita: hay repeticiones que dependen de ella.
    if patch.get("name", "") is None or patch.get("timezone", "") is None:
        raise HTTPException(status_code=422, detail="null_not_allowed")
    if "timezone" in patch and not is_timezone(patch["timezone"]):
        raise HTTPException(status_code=422, detail="invalid_timezone")
    with Session(get_engine()) as session:
        write_lock(session)  # ningún recordatorio se crea con la zona de antes entre medias
        home = session.get(HomeRecord, DEFAULT_HOME_ID)
        if home is None:
            raise HTTPException(status_code=404, detail="Home not found")
        _may_be_given(session, None, patch.get("agent"))
        notify = patch.get("notify_client_id")
        if notify is not None and not home_device_ok(session, home.id, notify):
            raise HTTPException(status_code=422, detail=INVALID_NOTIFY_DEVICE)
        for field, value in patch.items():
            setattr(home, field, value)
        session.add(home)
        if "timezone" in patch:
            move_to_timezone(session, home)
        add_audit(session, actor, decision, resource_type="home", resource_id=home.id)
        session.commit()
        session.refresh(home)
        view = _home_view(session, home)
    if "timezone" in patch:
        from_thread.run(request.app.state.automations.timezone_changed, view.id)
    return view


@router.get("/audit", dependencies=[gate("audit.read")])
async def get_audit(
    before: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    actor: Actor = Depends(current_actor),
) -> dict[str, Any]:
    """La auditoría (`audit_events`), la más nueva primero; `before` = un `id` para paginar. Un admin
    no ve los ids de las conversaciones privadas de otra persona (`masked`)."""
    return {"events": await asyncio.to_thread(list_events, actor, before, limit)}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_or_404(session: Session, client_id: str) -> ClientRecord:
    rec = session.get(ClientRecord, client_id)
    if rec is None or rec.retired_at is not None:
        raise HTTPException(status_code=404, detail="Client not found")
    return rec


def _get_device_for(
    session: Session, client_id: str, actor: Actor, action_id: str
) -> tuple[ClientRecord, Decision, Reach]:
    """El dispositivo y la decisión de `action_id` sobre él: el personal de un dueño solo lo toca un
    dueño o la máquina (`owner_required`, 403 `owner_only`, como en `/home/users`), y nadie el que
    puede algo que él no (403 `beyond_you`): rotar su clave sería entrar como él."""
    rec = _get_or_404(session, client_id)
    seen = _device_reach(session, client_id)
    decision = check(actor, ACTIONS[action_id], Resource(
        "device", client_id, owner=seen.role == OWNER, beyond=beyond(actor, seen), person=rec.user_id
    ))
    return rec, decision, seen


def _device_reach(session: Session, client_id: str) -> Reach:
    """El rol y los permisos de su persona, o los scopes de uno del hogar, y los agentes a los que da acceso. En uno personal, los de ella aunque el
    aparato tenga menos: con su clave se leen todas sus conversaciones privadas."""
    rec = _get_or_404(session, client_id)
    if rec.user_id is not None:
        m = session.get(MembershipRecord, (rec.user_id, rec.home_id))
        return _reach_of(session, m) if m is not None else Reach(None, None, [])
    try:
        agents = effective_agents(rec, None)
    except ValueError:  # ilegible: no concede ninguno
        agents = []
    return Reach(None, None, agents, scopes=effective_scopes(rec, None, None))


def _lock_device(session: Session, client_id: str, seen: Reach) -> None:
    _lock_if_same(session, seen, lambda: _device_reach(session, client_id), "device_changed")


def check_pairing_touches(session: Session, actor: Actor, ids: list[str]) -> None:
    """Un código que echa a estos Home Assistant, o que da otra clave a este aparato que vuelve, los
    toca: con la misma regla que retirarlos o rotarla (403 `beyond_you`)."""
    for client_id in ids:
        _get_device_for(session, client_id, actor, "pairing.open")


def _check_agent_consistency(default_agent: str | None, allowed_agents: list[str] | None) -> None:
    """422 si el estado resultante deja `default_agent` fuera de `allowed_agents`.

    `allowed_agents is None` = sin restricción; `[]` = todo denegado (#105), así que
    un `default_agent` con `[]` es inconsistente.
    """
    if default_agent is None or allowed_agents is None:
        return
    if default_agent.lower() not in [a.lower() for a in allowed_agents]:  # filas de la 2.x (C-1)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="default_agent must be one of allowed_agents",
        )


def check_household_scopes(scopes: frozenset[str], client_type: str | None) -> None:
    """Un aparato del hogar llega como mucho a `home:read` (#410) y `home:control` (#464), más
    `homeassistant:bridge` si es de tipo `ha` (#457): 422 si piden más."""
    if not scopes <= household_cap(client_type):
        raise HTTPException(status_code=422, detail=SCOPE_NOT_ALLOWED)


def _lists_to_json(data: dict[str, Any]) -> dict[str, Any]:
    """Serializa a JSON las listas que la BD guarda como texto (si vienen y no son null)."""
    for field in ("allowed_agents", "output_mode"):
        if data.get(field) is not None:
            data[field] = json.dumps(data[field])
    return data


# ---------------------------------------------------------------------------
# Aparatos (antes /home/devices)
# ---------------------------------------------------------------------------


# Los aparatos personales (de una persona) son una lectura sensible: quien no puede verlos (el
# desconocido) solo ve los del hogar, tanto en la lista como en el detalle (404, como si no existiera).
_PERSONAL_DEVICES = Depends(sees(HOME_DEVICES_PERSONAL_READ, audited=True))


@router.get(
    "/devices", response_model=list[ClientResponse],
    dependencies=[gate("home.devices.read")],
)
def list_clients(
    request: Request,
    session: Session = Depends(get_db_session),
    personal_ok: bool = _PERSONAL_DEVICES,
) -> list[ClientResponse]:
    records = session.exec(select(ClientRecord).where(ClientRecord.retired_at.is_(None))).all()  # type: ignore[union-attr]
    records = [r for r in records if personal_ok or r.user_id is None]
    # #473: quién está conectado ahora, leído en el event loop (la presencia vive allí).
    live = from_thread.run_sync(device_feed.presence_snapshot, request.app)
    return [_device_view(session, r, live.get(r.id)) for r in records]


def _device_view(session: Session, rec: ClientRecord, since: datetime | None) -> ClientResponse:
    view = device_feed.with_presence(ClientResponse.from_record(rec), since)
    membership = session.get(MembershipRecord, (rec.user_id, rec.home_id)) if rec.user_id else None
    view.effective_scopes = to_list(effective_scopes(rec, membership, custom_permissions(session, membership)))
    return view


def device_view(app: FastAPI, session: Session, rec: ClientRecord) -> ClientResponse:
    """`GET /home/devices/{id}` de este aparato, con su conexión de ahora (#473). Desde una ruta
    síncrona (lee la presencia en el event loop)."""
    since = from_thread.run_sync(device_feed.presence_of, app, rec.id)
    return _device_view(session, rec, since)


def publish_device(app: FastAPI, kind: Literal["device_added", "device_updated"], view: ClientResponse) -> None:
    """El `device_added`/`device_updated` de `/events` (#473). Desde una ruta síncrona."""
    from_thread.run_sync(
        device_feed.publish, app, device_feed.device_event(kind, view), view.user_id is not None
    )


def device_retired(app: FastAPI, client_id: str, *, personal: bool, keep: bool = False) -> None:
    """Un aparato retirado (o borrado con su persona): fuera sus sesiones vivas (4200) y
    `device_removed` por `/events` (#473; `personal`: el de una persona, que solo ven quienes
    pueden leer los personales). `keep`, como en `retire_client`. En el event loop."""
    close_client_sessions(app, client_id)
    if not keep:
        tools_routes.release_device(app, client_id)  # sus familias del hogar quedan vacantes
    device_feed.publish(app, device_feed.removed_event(client_id), personal)


def free_name(session: Session, home_id: str, user_id: str | None, name: str) -> str:
    """`name`, o `name 2`, `name 3`… si ya lo lleva otro aparato sin retirar del mismo dueño (la
    persona, o el hogar): dos teles son dos aparatos que se distinguen."""
    used = set(session.exec(
        select(ClientRecord.name).where(
            ClientRecord.home_id == home_id,
            ClientRecord.user_id == user_id,
            ClientRecord.retired_at.is_(None),  # type: ignore[union-attr]
        )
    ).all())
    free, n = name, 1
    while free in used:
        n += 1
        free = f"{name[:190]} {n}"
    return free


def create_client_record(
    session: Session,
    body: ClientCreate,
    *,
    client_id: str | None = None,
    user_id: str | None = None,
    capabilities: list[str] | None = None,
    installation_id: str | None = None,
    on_add: Callable[[Session, ClientRecord], None] | None = None,
) -> ClientRecord:
    """Crea el cliente: la única vía, la usan `POST /home/devices`, el emparejamiento (#317) y
    el inicio de sesión (M20, un dispositivo personal con `user_id`). `client_id` fija el id; si
    no, uno nuevo. Guarda solo el hash de `body.client_key` (M20): quien necesite enseñar la
    clave la pone en `body` antes. `on_add(session, record)` escribe lo que deba ir en la transacción
    del alta (la auditoría): si falla, no hay aparato."""
    if client_id == GatewayProvider.id:
        # Reserved: the call log shows a gateway tool's provider under this id (`tools.store`).
        raise ValueError("reserved client id")
    _check_agent_consistency(body.default_agent, body.allowed_agents)
    scopes = normalize_scopes(body.scopes) if body.scopes is not None else DEFAULT_SCOPES
    if user_id is None:
        check_household_scopes(scopes, body.client_type)
    data = _lists_to_json(body.model_dump())
    data["scopes"] = json.dumps(to_list(scopes))
    data["key_hash"] = hash_key(data.pop("client_key") or new_key())
    data["user_id"] = user_id  # M20: con usuario, un dispositivo personal (un inicio de sesión)
    data["capabilities"] = json.dumps(capabilities) if capabilities is not None else None
    data["installation_id"] = installation_id
    if client_id is not None:
        data["id"] = client_id
    record = ClientRecord(**data)
    session.add(record)
    try:
        session.flush()  # aquí salta la `client_key` repetida, antes de la auditoría
    except IntegrityError:
        # client_key duplicada (única restricción alcanzable tras validar la entrada; la de
        # `installation_id` no: el login la busca y la crea con la escritura ya tomada).
        # `from None` y sin loguear la excepción: su mensaje/parámetros contienen la
        # client_key completa (credencial bearer, G-27a).
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="client_key already exists"
        ) from None
    if on_add is not None:  # la fila de auditoría del alta, en la misma transacción
        on_add(session, record)
    session.commit()
    session.refresh(record)
    return record


@router.post("/devices", response_model=ClientWithKey, status_code=status.HTTP_201_CREATED)
def create_client(
    body: ClientCreate,
    request: Request,
    session: Session = Depends(get_db_session),
    decision: Decision = gate("home.devices.create"),
    actor: Actor = Depends(current_actor),
) -> ClientWithKey:
    body = with_creator_agents(actor, decision, body, "device")
    key = body.client_key or new_key()
    record = create_client_record(
        session, body.model_copy(update={"client_key": key}),
        on_add=lambda s, r: add_audit(
            s, actor, decision, resource_type="device", resource_id=r.id,
            detail=_scopes_delta(frozenset(), normalize_scopes(json.loads(r.scopes))),
        ),
    )
    view = device_view(request.app, session, record)
    publish_device(request.app, "device_added", view)
    return ClientWithKey(**view.model_dump(), client_key=key)


@router.get(
    "/devices/{client_id}", response_model=ClientResponse,
    dependencies=[gate("home.devices.read")],
)
def get_client(
    client_id: str,
    request: Request,
    session: Session = Depends(get_db_session),
    actor: Actor = Depends(current_actor),
) -> ClientResponse:
    rec = _get_or_404(session, client_id)
    if rec.user_id is not None:  # el personal de alguien: lectura sensible, audita el permitido
        decision = safe_authorize(actor, HOME_DEVICES_PERSONAL_READ)
        if decision.effect != "allow":
            raise HTTPException(status_code=404, detail="Client not found")
        from_thread.run(
            partial(audit, actor, decision, resource_type="device", resource_id=client_id)
        )
    view = device_view(request.app, session, rec)
    view.tools = _tools_of(request.app, client_id)
    return view


def _tools_of(app: FastAPI, client_id: str) -> DeviceTools | None:
    """Lo que el aparato ofrece al agente ahora (#480); null si no declaró nada o caducó."""
    registry = tools_routes.tool_catalog(app)
    catalog = registry.catalog_of(client_id, time.monotonic()) if registry is not None else None
    if catalog is None:
        return None
    return DeviceTools(
        family=catalog.family,
        tools=[
            DeviceToolSpec(name=t.name, confirm=t.confirm, level=t.level, enabled=t.enabled)
            for t in catalog.tools
        ],
        online=tools_routes.events_open(app, client_id),
    )


@router.put("/devices/{client_id}/tools/{tool}", status_code=status.HTTP_204_NO_CONTENT,
            dependencies=[gate("home.devices.tools.set")])
def set_device_tool(
    client_id: str,
    tool: str,
    body: ToolSwitch,
    request: Request,
    session: Session = Depends(get_db_session),
    actor: Actor = Depends(current_actor),
) -> None:
    """Activa o desactiva una herramienta del aparato: desactivada, no se ofrece al agente ni se
    puede llamar. Se guarda aunque el aparato aún no la declare (vale cuando la declare)."""
    if not TOOL_NAME.fullmatch(tool):
        raise HTTPException(status_code=422, detail={"code": "invalid_tool"})
    _, decision, _ = _get_device_for(session, client_id, actor, "home.devices.tools.set")
    if tools_store.set_tool_enabled(session, client_id, tool, body.enabled):
        add_audit(session, actor, decision, resource_type="device", resource_id=client_id,
                  target=tool, detail={"active": body.enabled})
        session.commit()
    # En el loop: el espejo del catálogo y, si cambia lo que ofrece, el reenvío al plugin. Con lo
    # que hay en la BD tras el commit, no con lo pedido: otro admin pudo cambiarlo justo después y
    # su `set_enabled` llegar antes que este.
    enabled = session.get(DisabledToolRecord, (client_id, tool), populate_existing=True) is None
    registry = tools_routes.tool_catalog(request.app)
    if registry is not None:
        from_thread.run_sync(registry.set_enabled, client_id, tool, enabled)


@router.get("/tools/families", dependencies=[gate("tools.families.read")])
def list_tool_families(actor: Actor = Depends(current_actor)) -> list[dict[str, Any]]:
    """Las familias del hogar (`tv`) y el aparato que tiene cada una."""
    return tools_store.list_families(actor.home_id or DEFAULT_HOME_ID)


@router.put("/tools/families/{family}")
def assign_tool_family(
    family: str,
    body: FamilyAssign,
    request: Request,
    session: Session = Depends(get_db_session),
    decision: Decision = gate("tools.families.assign"),
    actor: Actor = Depends(current_actor),
) -> dict[str, Any]:
    """Un admin da una familia del hogar a un aparato del hogar (o la deja libre con `null`:
    vacante, nadie la toma hasta que un admin la asigne). El que la tenía deja de servirla al
    momento; a los dos se les corta el `/events` para que vuelvan a declarar su catálogo."""
    if family not in HOUSEHOLD_FAMILIES:
        raise HTTPException(status_code=404, detail={"code": "family_not_found"})
    home_id = actor.home_id or DEFAULT_HOME_ID
    if body.device_id is not None:
        rec = _get_or_404(session, body.device_id)
        if rec.home_id != home_id:
            raise HTTPException(status_code=404, detail="Client not found")
        if rec.user_id is not None:
            raise HTTPException(status_code=422, detail={"code": "family_not_allowed"})
        if not rec.is_active or TOOLS_PROVIDE not in effective_scopes(rec, None, None):
            # No podría servirla: la familia quedaría reservada a un aparato que no la ofrece.
            raise HTTPException(status_code=422, detail={"code": "device_cannot_provide"})

    def reaches() -> dict[str, Reach]:  # el que la recibe y el que la pierde
        ids = (tools_store.family_device(session, home_id, family), body.device_id)
        return {cid: _device_reach(session, cid) for cid in ids if cid is not None}

    seen = reaches()
    for client_id in seen:
        _get_device_for(session, client_id, actor, "tools.families.assign")
    _lock_if_same(session, seen, reaches, "device_changed")
    changed = tools_store.assign_family(session, home_id, family, body.device_id)
    if changed:
        add_audit(session, actor, decision, resource_type="tool_family", resource_id=family,
                  target=body.device_id)
        session.commit()
        from_thread.run_sync(_family_assigned, request.app, family, body.device_id)
    return {"family": family, "device_id": body.device_id, "assigned": body.device_id is not None}


def _family_assigned(app: FastAPI, family: str, device_id: str | None) -> None:
    registry = tools_routes.tool_catalog(app)
    if registry is None:
        return
    previous = registry.owner_of(family)
    registry.assign(family, device_id)
    if device_id != previous:
        # Que vuelvan a declarar: el nuevo la registra; el anterior recibe `family_in_use`.
        for cid in (device_id, previous):
            if cid is not None:
                close_client_events(app, cid)


@router.get("/devices/{client_id}/profiles", dependencies=[gate("home.devices.profiles.read")])
def list_device_profiles(
    client_id: str,
    session: Session = Depends(get_db_session),
    actor: Actor = Depends(current_actor),
) -> list[dict[str, Any]]:
    """Los perfiles personales que el aparato declaró (#480) y a qué persona está enlazado cada
    uno."""
    _get_device_for(session, client_id, actor, "home.devices.profiles.read")
    return tools_store.list_profiles(client_id)


class ProfileLink(BaseModel):
    user_id: str | None


def _check_profile_people(
    session: Session, actor: Actor, action_id: str, client_id: str, profile_id: str, user_id: str | None = None
) -> Callable[[Session], None]:
    """403 `beyond_you` si la persona que recibe el perfil, o la que lo tiene, puede algo que quien lo pide
    no, y `owner_required` si el perfil ya es de otra persona (quitárselo o dárselo a otro es solo de un
    dueño o la máquina: sus datos en el aparato son de ella). Devuelve el cerrojo (409 `user_changed`)
    para la transacción del cambio."""
    profile = session.get(DeviceProfileRecord, (client_id, profile_id))
    holder = profile.user_id if profile is not None else None

    def reaches(s: Session) -> dict[str, Reach]:
        profile = s.get(DeviceProfileRecord, (client_id, profile_id))
        ids = (profile.user_id if profile is not None else None, user_id)
        people = {uid: s.get(MembershipRecord, (uid, DEFAULT_HOME_ID)) for uid in ids if uid is not None}
        return {uid: _reach_of(s, m) for uid, m in people.items() if m is not None}

    seen = reaches(session)
    for uid, reach in seen.items():
        # El perfil de un dueño no es su cuenta; el de otra persona, sí es suyo.
        theirs = uid == holder and uid != actor.user_id and uid != user_id
        check(actor, ACTIONS[action_id], Resource(
            "person", uid, owner=theirs, beyond=beyond(actor, reach)
        ))
    return lambda s: _lock_if_same(s, seen, lambda: reaches(s), "user_changed")


@router.put("/devices/{client_id}/profiles/{profile_id}", status_code=status.HTTP_204_NO_CONTENT,
            dependencies=[gate("home.devices.profiles.link")])
def link_device_profile(
    client_id: str,
    profile_id: str,
    body: ProfileLink,
    session: Session = Depends(get_db_session),
    actor: Actor = Depends(current_actor),
) -> None:
    _, decision, _ = _get_device_for(session, client_id, actor, "home.devices.profiles.link")
    lock = _check_profile_people(
        session, actor, "home.devices.profiles.link", client_id, profile_id, body.user_id
    )
    try:  # el enlace vive en `tools_store`: la fila va en su transacción, solo si hay cambio
        tools_store.link_profile(
            client_id, profile_id, body.user_id, lock=lock,
            on_change=lambda s: add_audit(
                s, actor, decision, resource_type="device", resource_id=client_id
            ),
        )
    except tools_store.ProfileNotFound:
        raise HTTPException(status_code=404, detail={"code": "profile_not_found"}) from None
    except tools_store.ProfileConflict:
        raise HTTPException(status_code=409, detail={"code": "profile_conflict"}) from None
    except tools_store.InvalidUser:
        raise HTTPException(status_code=422, detail={"code": "invalid_user"}) from None


@router.delete("/devices/{client_id}/profiles/{profile_id}", status_code=status.HTTP_204_NO_CONTENT,
               dependencies=[gate("home.devices.profiles.delete")])
def delete_device_profile(
    client_id: str,
    profile_id: str,
    session: Session = Depends(get_db_session),
    actor: Actor = Depends(current_actor),
) -> None:
    _, decision, _ = _get_device_for(session, client_id, actor, "home.devices.profiles.delete")
    lock = _check_profile_people(session, actor, "home.devices.profiles.delete", client_id, profile_id)
    if not tools_store.delete_profile(
        client_id, profile_id, lock=lock,
        on_change=lambda s: add_audit(s, actor, decision, resource_type="device", resource_id=client_id),
    ):
        raise HTTPException(status_code=404, detail={"code": "profile_not_found"})


@router.patch(
    "/devices/{client_id}", response_model=ClientResponse,
    dependencies=[gate("home.devices.update")],
)
def update_client(
    client_id: str,
    body: ClientUpdate,
    request: Request,
    session: Session = Depends(get_db_session),
    actor: Actor = Depends(current_actor),
) -> ClientResponse:
    rec, decision, seen = _get_device_for(session, client_id, actor, "home.devices.update")
    if "allowed_agents" in body.model_fields_set and rec.user_id is None:  # al personal lo limita su persona
        check_device_agents(actor, decision, body.allowed_agents, "device", client_id)
    if body.scopes is not None and rec.user_id is None:
        check_device_scopes(actor, decision, normalize_scopes(body.scopes), "device", client_id)
    # Releída con la escritura tomada (después de decidir: un deny se apunta por otra conexión). Si
    # acaba de cerrar sesión, 404: desactivar una fila que va a volver a entrar se perdería.
    _lock_device(session, client_id, seen)
    patch = body.model_dump(exclude_unset=True)
    # Solo si el PATCH toca alguno de los dos campos: una fila antigua inconsistente
    # que se edita por otros campos no debe fallar (solo se valida la entrada, #122).
    if "default_agent" in patch or "allowed_agents" in patch:
        _may_be_given(session, rec.user_id, patch.get("default_agent"), patch.get("allowed_agents"),
                      departures.device_agents(rec))
        _check_agent_consistency(
            patch.get("default_agent", rec.default_agent),
            patch["allowed_agents"]
            if "allowed_agents" in patch
            else (json.loads(rec.allowed_agents) if rec.allowed_agents else None),
        )
    if "scopes" in patch:
        scopes = normalize_scopes(patch["scopes"])
        # Uno del hogar, hasta su tope; uno personal solo puede perder lo que pidió (para pedir
        # más, su persona inicia sesión otra vez).
        limit = household_cap(patch.get("client_type", rec.client_type)) if rec.user_id is None else normalize_scopes(
            ClientResponse.from_record(rec).scopes
        )
        if not scopes <= limit:
            raise HTTPException(status_code=422, detail=SCOPE_NOT_ALLOWED)
        patch["scopes"] = json.dumps(to_list(scopes))
    elif (
        rec.user_id is None
        and rec.client_type == HA
        and "client_type" in patch
        and patch["client_type"] != HA
    ):
        # Un aparato del hogar que deja de ser `ha` pierde el puente (#457) y `home:announce`
        # (#471) también guardados: volver a `ha` no se los devuelve en silencio. Sigue siendo 200.
        stored = [s for s in ClientResponse.from_record(rec).scopes if s not in HA_ONLY]
        patch["scopes"] = json.dumps(to_list(stored))
    before = normalize_scopes(ClientResponse.from_record(rec).scopes)
    after = normalize_scopes(json.loads(patch["scopes"])) if "scopes" in patch else before
    delta: dict[str, Any] = _scopes_delta(before, after)
    if "is_active" in patch:
        delta["active"] = patch["is_active"]
    for field, value in _lists_to_json(patch).items():
        setattr(rec, field, value)
    session.add(rec)
    add_audit(session, actor, decision, resource_type="device", resource_id=client_id, detail=delta)
    session.commit()
    session.refresh(rec)
    # Desactivado: fuera ya todo lo vivo. Con otra configuración, su /events se rehace al
    # reconectar (con `resync`): sus adaptadores no se recalculan en caliente.
    cut = close_client_sessions if patch.get("is_active") is False else close_client_events
    from_thread.run_sync(cut, request.app, client_id)  # ruta síncrona: el corte, en el loop
    view = device_view(request.app, session, rec)
    publish_device(request.app, "device_updated", view)
    return view


def retire_client(
    session: Session,
    rec: ClientRecord,
    on_retire: Callable[[Session], None] | None = None,
    *,
    keep: bool = False,
    commit: bool = True,
) -> None:
    """Retirar, no borrar (M20): sus conversaciones conservan hogar y dispositivo. La clave pasa
    a un valor que nadie conoce y deja de ser dispositivo de avisos donde estuviera elegido
    (#407). Sus sesiones vivas las corta `close_client_sessions`. `on_retire(session)` escribe la
    fila de auditoría en la misma transacción.

    Conserva su `installation_id`: si vuelve a entrar o a emparejarse, es el mismo aparato. Menos el
    personal que un admin desactivó: su persona no lo reactiva retirándolo y entrando otra vez.
    `keep`: el aparato cierra su propia sesión. Conserva además dónde estaba elegido para los avisos
    y las herramientas que un admin le desactivó; en cualquier otro retiro se borran. `commit=False`:
    va en la transacción de quien llama (varios a la vez, todo o nada)."""
    if not keep:
        clear_notify_device(session, rec.id)
        tools_store.forget_device(session, rec.id)  # sus familias del hogar quedan vacantes
    if rec.user_id is not None and not rec.is_active:
        rec.installation_id = None
    # Sus perfiles personales (#480) no sirven a un aparato retirado: fuera, no solo sin enlazar.
    session.execute(delete(DeviceProfileRecord).where(
        col(DeviceProfileRecord.client_id) == rec.id
    ))
    rec.retired_at = datetime.now(UTC)
    rec.is_active = False
    rec.key_hash = hash_key(new_key())  # nadie conoce la clave: ya no vale
    session.add(rec)
    if on_retire is not None:
        on_retire(session)
    if commit:
        session.commit()


def close_client_sessions(app: FastAPI, client_id: str) -> None:
    """Cierra ya (4200) las sesiones vivas de un cliente, sin esperar a la revalidación, y su
    `/events` (también el que sigue vivo sin conexión para reanudar, #412), su dictado y sus /v1."""
    for bridge in app.state.client_registry.for_client(client_id):
        bridge.revoke()
    dictation_routes.revoke(client_id)
    openai_routes.revoke(client_id)  # sus /v1 en curso
    forget_dictations(app, device_id=client_id)
    close_client_events(app, client_id)
    tools_routes.drop_device(app, client_id)  # #480: retirado o con otra clave, sin gracia
    ha_link = getattr(app.state, "ha_link", None)
    if ha_link is not None:
        # El puente de Home Assistant (#457), si es suyo: 4200 sin esperar a la revalidación.
        task = asyncio.get_running_loop().create_task(ha_link.revoke(client_id))
        _ha_revocations.add(task)
        task.add_done_callback(_ha_revocations.discard)


def forget_dictations(
    app: FastAPI, *, device_id: str | None = None, user_id: str | None = None
) -> None:
    """G2: the dictations kept in memory for that device or person are dropped when it is cut
    (a retired, deactivated or re-keyed device; a deactivated or deleted person)."""
    pairing = getattr(app.state, "vocabulary_pairing", None)
    if pairing is not None:
        pairing.forget(device_id, user_id)


# Las revocaciones del puente en vuelo: una referencia para que el GC no las corte a medias.
_ha_revocations: set[asyncio.Task] = set()


def close_client_events(app: FastAPI, client_id: str) -> None:
    """Corta su `/events`, su `/home/ha/stream` y su `/system/state/stream` ya: al reconectar se
    rehacen con su configuración y sus permisos de ahora."""
    events = getattr(app.state, "events", None)
    if events is not None:
        events.close_device(client_id)
    ha_home = getattr(app.state, "ha_home", None)
    if ha_home is not None:
        ha_home.close_client(client_id)
    system_routes.close_state_streams(client_id)
    # #480: reconecta y vuelve a declarar su catálogo; entre medias, la gracia.
    tools_routes.mark_disconnected(app, client_id)


async def close_person_events(app: FastAPI, user_id: str | None) -> None:
    """Rehace lo abierto de esa persona (None = de todos): un agente de Fogar está listo, o ha dejado de
    estarlo."""
    def ids() -> list[str]:
        with Session(get_engine()) as session:
            if user_id is not None:
                return _device_ids(session, user_id)
            return list(session.exec(select(ClientRecord.id).where(col(ClientRecord.retired_at).is_(None))).all())

    for device_id in await asyncio.to_thread(ids):
        close_client_events(app, device_id)


def _only_an_owner_if_it_holds_others(session: Session, client_id: str, actor: Actor, action: str) -> None:
    """Un aparato con el perfil enlazado de otra persona: retirarlo o quedarse con su llave, solo un dueño
    o la máquina (con la llave se reciben las llamadas de herramientas de sus conversaciones)."""
    holders = set(session.exec(select(DeviceProfileRecord.user_id).where(
        DeviceProfileRecord.client_id == client_id, col(DeviceProfileRecord.user_id).is_not(None)
    )).all())
    for uid in holders - {actor.user_id}:
        check(actor, ACTIONS[action], Resource("person", uid, owner=True))


def _retire_client_record(client_id: str, actor: Actor) -> bool:
    """Retira el aparato; True si era el de una persona."""
    with Session(get_engine()) as session:
        rec, decision, seen = _get_device_for(session, client_id, actor, "home.devices.delete")
        # Retirarlo borra sus perfiles y, al volver a emparejarlo, el de otra persona saldría libre.
        _only_an_owner_if_it_holds_others(session, client_id, actor, "home.devices.delete")
        _lock_device(session, client_id, seen)
        personal = rec.user_id is not None
        retire_client(
            session, rec,
            lambda s: add_audit(s, actor, decision, resource_type="device", resource_id=client_id),
        )
        return personal


@router.delete(
    "/devices/{client_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[gate("home.devices.delete")],
)
async def delete_client(
    client_id: str, request: Request, actor: Actor = Depends(current_actor)
) -> None:
    personal = await asyncio.to_thread(_retire_client_record, client_id, actor)
    device_retired(request.app, client_id, personal=personal)


@router.post(
    "/devices/{client_id}/rotate-key", response_model=ClientWithKey,
    dependencies=[gate("home.devices.rotate_key")],
)
def rotate_client_key(
    client_id: str,
    request: Request,
    session: Session = Depends(get_db_session),
    actor: Actor = Depends(current_actor),
) -> ClientWithKey:
    rec, decision, seen = _get_device_for(session, client_id, actor, "home.devices.rotate_key")
    # La pregunta es «¿es dueño?»: con `rotate_key`, de CREDENTIAL, ni un dueño pasaría sobre otra persona.
    _only_an_owner_if_it_holds_others(session, client_id, actor, "home.devices.update")
    _lock_device(session, client_id, seen)
    for _ in range(_ROTATE_KEY_ATTEMPTS):
        key = new_key()
        rec.key_hash = hash_key(key)
        session.add(rec)
        try:
            session.flush()
        except IntegrityError:
            # Colisión de client_key: reintento con otra. Sin loguear ni encadenar la
            # excepción (su mensaje lleva la clave, G-27a).
            session.rollback()
            continue
        add_audit(session, actor, decision, resource_type="device", resource_id=client_id)
        session.commit()
        break
    else:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="could not generate a unique client_key"
        ) from None
    session.refresh(rec)
    from_thread.run_sync(close_client_sessions, request.app, client_id)  # la clave vieja ya no vale
    return ClientWithKey(**device_view(request.app, session, rec).model_dump(), client_key=key)
