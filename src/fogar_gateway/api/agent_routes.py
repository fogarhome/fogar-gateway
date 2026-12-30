"""
agent_routes.py
~~~~~~~~~~~~~~~
Los agentes de OpenClaw vistos desde Fogar.

  GET   /home/agents             — todos: los que creó Fogar (de una persona o comunes) y los demás
  POST  /home/agents             — uno común, cerrado; nace `pending` y nadie lo usa hasta estar `ready`
  PATCH /home/agents/{id}        — nombre y modelo (sin parar a nadie) y lo que puede usar (`pending`
                                   hasta comprobarlo)
  POST  /home/agents/{id}/retry  — vuelve a intentarlo, o a cerrarlo si alguien lo abrió
  DELETE /home/agents/{id}       — lo elimina: no contesta desde ya y a los 30 días se borra, con sus
                                   conversaciones (también las privadas de otros)
  POST  /home/agents/{id}/recover — lo recupera antes de esa fecha (409 `too_late`)
  POST  /home/users/{id}/agent   — uno propio para quien ya existe; deja los que tenía

Los que no creó Fogar solo se enseñan (404 `agent_not_managed` al tocarlos). Quién usa uno común se
cambia en la persona (`allowed_agents`). Crear uno se lo da a quien tenga «todos»: hace falta tenerlos
(403 `agents_not_yours`), y poder usarlo para cambiarlo; ampliar lo que puede usar uno común, también
«todos» (si no, quien lo usa se daría a sí mismo más). El propio de alguien, solo quien puede con ella, y
si ella cambia mientras tanto, 409 `user_changed`. No se elimina el de la casa, el de por defecto ni el
único de alguien o de un aparato (409, `departures.why_it_stays`; la lista ya lo dice en `stays`).
"""

import asyncio
import json
from collections.abc import Coroutine
from datetime import datetime
from functools import partial
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlmodel import Session, col, select, update

from fogar_gateway.api.deps import check, current_actor, gate, require_scope
from fogar_gateway.api.home_routes import (
    Reach,
    UserResponse,
    _agents_of,
    _agents_text,
    _get,
    _lock_person,
    _only_its_own,
    _reach_of,
    _view,
    beyond,
    close_person_events,
    deny,
    more_agents,
)
from fogar_gateway.db.database import get_engine, write_lock
from fogar_gateway.db.models import (
    DEFAULT_HOME_ID,
    ClientRecord,
    MembershipRecord,
    PersonalAgentRecord,
    UserRecord,
)
from fogar_gateway.models.admin_schemas import AgentCreate, AgentUpdate, OwnAgent
from fogar_gateway.services import departures
from fogar_gateway.services.agent_setup import (
    AgentSetup,
    NameTaken,
    NoAdmin,
    NotReady,
    UnknownModel,
    same,
)
from fogar_gateway.services.audit import add_audit, audit_required
from fogar_gateway.services.authz import ACTIONS, Actor, Decision, Resource
from fogar_gateway.services.openclaw import closed_agents
from fogar_gateway.services.openclaw.client import OrchestratorRequestError
from fogar_gateway.services.openclaw.execution import execution
from fogar_gateway.services.openclaw.failures import ORCHESTRATOR_ERROR
from fogar_gateway.services.personal_agents import (
    ERASING,
    PENDING,
    PURGED,
    READY,
    REMOVED,
    AgentTaken,
    common_ids,
    foreign_and_waiting,
    groups_of,
    id_for,
    of_person,
    only_a_name,
    reserve,
    stored_groups,
)
from fogar_gateway.services.scopes import HOME_READ, OWNER

router = APIRouter(prefix="/home", dependencies=[Depends(require_scope(HOME_READ))])


class AgentState(BaseModel):
    id: str
    state: str  # pending | ready
    reason: str | None  # por qué está parado (`services/agent_setup.py`)


class AgentRow(BaseModel):
    id: str
    name: str | None
    default: bool  # el de OpenClaw
    model: str | None
    terminal: str  # none | sandbox | server | node (`openclaw/execution.py`)
    files: str
    kind: Literal["own", "common", "unmanaged"]
    user_id: str | None  # de quién es, si es propio; null también si su persona se borró
    state: str | None  # null en los que no gestiona Fogar
    reason: str | None
    tools: list[str] | None  # sus grupos; null en los que no gestiona Fogar
    people: list[str]  # quién puede usarlo ahora mismo
    household: bool  # los aparatos del hogar sin lista propia
    left_at: datetime | None = None  # eliminado desde; null = no lo está
    purge_at: datetime | None = None  # eliminado: cuándo se borra
    with_person: bool = False  # se fue con su persona: se recupera con ella
    stays: departures.Stays | None = None  # por qué no se puede eliminar aún


async def _orchestrator[T](call: Coroutine[Any, Any, T]) -> T:
    """Lo que se le pide a OpenClaw, con cada fallo en su respuesta."""
    try:
        return await call
    except NameTaken:
        raise HTTPException(409, "agent_name_taken") from None
    except UnknownModel:
        raise HTTPException(422, "model_not_found") from None
    except NotReady:
        raise HTTPException(409, "agent_not_ready") from None
    except NoAdmin:
        raise HTTPException(503, "no_admin") from None
    except OrchestratorRequestError as e:
        code = str(e)  # estable
        raise HTTPException(502 if code == ORCHESTRATOR_ERROR else 503, code) from None


def _state(row: PersonalAgentRecord) -> AgentState:
    return AgentState(id=row.agent_id, state=row.state, reason=row.reason)


def _rows(config: dict, default: str | None, roster: list[str]) -> list[AgentRow]:
    entries = closed_agents.entries(config)
    with Session(get_engine()) as session:
        managed = {r.agent_id: r for r in session.exec(select(PersonalAgentRecord)).all()}
        people: list[tuple[str, frozenset[str], list[str] | None]] = []
        names: dict[str, str] = {}
        left: dict[str, datetime | None] = {}
        for user, m in session.exec(
            select(UserRecord, MembershipRecord)
            .join(MembershipRecord, col(MembershipRecord.user_id) == col(UserRecord.id))
            .where(MembershipRecord.home_id == DEFAULT_HOME_ID).order_by(col(UserRecord.created_at))
        ).all():
            names[user.id], left[user.id] = user.display_name, user.purge_at
            if user.is_active:
                denied, waiting = foreign_and_waiting(session, user.id)
                people.append((user.id, denied, [] if waiting else _agents_of(m)))
        household, _ = foreign_and_waiting(session, None)
        stays = {i: departures.why_it_stays(session, i, default) for i, r in managed.items() if r.purge_at is None}
    ids = list(dict.fromkeys([*roster, *managed]))
    out = []
    for place in execution(config, ids):
        agent = place["agent"]
        entry, row = entries.get(agent), managed.get(agent)
        exists = agent in roster
        if row is not None and exists and only_a_name(row):
            row = None  # el que hay en OpenClaw con ese nombre no es el de Fogar
        if row is not None and row.reason == PURGED:
            continue
        out.append(AgentRow(
            id=agent, default=agent == default,
            name=(entry or {}).get("name") or (row and (row.name or names.get(row.user_id or ""))) or None,
            model=closed_agents.model_id((entry or {}).get("model")) or (row and row.model)
            or closed_agents.default_model(config),
            terminal=place["terminal"] if exists else "none", files=place["files"] if exists else "none",
            kind="unmanaged" if row is None else "common" if row.shared else "own",
            user_id=row.user_id if row else None, state=row.state if row else None,
            reason=row.reason if row else None, tools=list(groups_of(row)) if row else None,
            people=[u for u, denied, mine in people
                    if exists and agent not in denied and (mine is None or agent in mine)],
            household=exists and agent not in household,
            left_at=row.purge_at - departures.KEEP if row and row.purge_at else None,
            purge_at=row.purge_at if row else None,
            with_person=bool(row and row.purge_at and left.get(row.user_id or "") == row.purge_at),
            stays=stays.get(agent) if row else None,
        ))
    return out


@router.get("/agents", dependencies=[gate("home.agents.list")])
async def list_agents(request: Request) -> dict[str, list[AgentRow]]:
    config, default, roster = await _orchestrator(request.app.state.agent_setup.agents())
    return {"agents": await asyncio.to_thread(_rows, config, default, roster)}


async def _free(setup: AgentSetup, agent_id: str, model: str | None) -> None:
    """Solo con OpenClaw a mano: aquí sí se puede esperar, y un nombre ajeno no se queda reservado."""
    if not await _orchestrator(setup.check_new(agent_id, model)):
        raise HTTPException(503, "orchestrator_unavailable")


def _create_common(body: AgentCreate, actor: Actor, decision: Decision) -> AgentState:
    if more_agents(actor, None):
        raise deny(actor, decision, "agents_not_yours", "agent", body.id)
    with Session(get_engine()) as session:
        write_lock(session)
        try:
            row = reserve(session, body.id, None, body.model, free=True, name=body.name,
                          tools=body.tools or closed_agents.ALL_GROUPS)
        except AgentTaken:
            session.rollback()
            raise HTTPException(409, "agent_name_taken") from None
        add_audit(session, actor, decision, resource_type="agent", resource_id=body.id,
                  detail={"tools": row.tools})
        session.commit()
        return _state(row)


@router.post("/agents", response_model=AgentState, status_code=status.HTTP_201_CREATED)
async def create_agent(
    body: AgentCreate, request: Request, decision: Decision = gate("home.agents.create"),
    actor: Actor = Depends(current_actor),
) -> AgentState:
    setup = request.app.state.agent_setup
    await _free(setup, body.id, body.model)
    view = await asyncio.to_thread(_create_common, body, actor, decision)
    setup.poke()
    return view


def _for_change(
    agent_id: str, actor: Actor, decision: Decision, *, leaving: bool = False
) -> tuple[PersonalAgentRecord, Reach | None]:
    """El agente, si `actor` puede cambiarlo, y lo que se miró de su persona para decidirlo. `leaving`: vale
    también con su persona de baja."""
    seen = None
    with Session(get_engine()) as session:
        row = session.get(PersonalAgentRecord, agent_id.lower())
        if row is None or (row.user_id is None and not row.shared):
            raise HTTPException(404, "agent_not_managed")
        if row.user_id is not None:
            _, m = _get(session, row.user_id, leaving=leaving)
            seen = _reach_of(session, m)
            check(actor, ACTIONS[decision.action],
                  Resource("person", row.user_id, owner=m.role == OWNER, beyond=beyond(actor, seen)))
        elif more_agents(actor, [row.agent_id]):
            raise deny(actor, decision, "agents_not_yours", "agent", row.agent_id)
        session.expunge(row)
        return row, seen


def _still(row: PersonalAgentRecord, seen: Reach | None, session: Session | None = None) -> None:
    """409 `user_changed` si su persona ya no es como se miró al decidir (toma la escritura)."""
    if row.user_id is None or seen is None:
        return
    if session is not None:
        _lock_person(session, row.user_id, seen, leaving=True)  # el agente lo mira `same`
        return
    with Session(get_engine()) as own:
        _lock_person(own, row.user_id, seen, leaving=True)


def _save(row: PersonalAgentRecord, values: dict[str, Any], seen: Reach | None) -> AgentState:
    """409 si entre medias dejó de estar como se miró (el agente, o su persona)."""
    with Session(get_engine()) as session:
        _still(row, seen, session)
        done = session.exec(update(PersonalAgentRecord).where(*same(row)).values(**values)).rowcount
        session.commit()
        now = session.get(PersonalAgentRecord, row.agent_id)
        if not done or now is None:
            raise HTTPException(409, "agent_not_ready")
        return _state(now)


@router.patch("/agents/{agent_id}", response_model=AgentState)
async def update_agent(
    agent_id: str, body: AgentUpdate, request: Request, decision: Decision = gate("home.agents.update"),
    actor: Actor = Depends(current_actor),
) -> AgentState:
    setup = request.app.state.agent_setup
    row, seen = await asyncio.to_thread(_for_change, agent_id, actor, decision)
    if row.purge_at is not None:
        raise HTTPException(409, "agent_leaving")
    if body.tools and row.user_id is not None and row.user_id == actor.user_id:
        raise await asyncio.to_thread(deny, actor, decision, "own_agents", "agent", row.agent_id)
    if body.tools and row.shared and set(body.tools) - set(groups_of(row)) and more_agents(actor, None):
        raise await asyncio.to_thread(deny, actor, decision, "agents_not_yours", "agent", row.agent_id)
    if row.state != READY:
        raise HTTPException(409, "agent_not_ready")
    change: dict[str, str] = body.model_dump(include={"name", "model"}, exclude_unset=True)
    values: dict[str, Any] = dict(change)
    detail = {"changed": ",".join(sorted(body.model_fields_set))}
    tools = stored_groups(body.tools)
    if body.tools and tools != stored_groups(groups_of(row)):
        values |= {"tools": tools, "state": PENDING, "reason": None}
        detail |= {"was_tools": stored_groups(groups_of(row)), "tools": tools}
    # Antes de tocar OpenClaw: con su persona cambiada o sin fila de auditoría no se cambia nada.
    await asyncio.to_thread(_still, row, seen)
    await audit_required(actor, decision, resource_type="agent", resource_id=row.agent_id, detail=detail)
    await _orchestrator(setup.edit(row, change))
    if not values:
        return _state(row)
    view = await asyncio.to_thread(_save, row, values, seen)
    if "tools" in values:
        await close_person_events(request.app, row.user_id)
        setup.poke()
    return view


@router.post("/agents/{agent_id}/retry", response_model=AgentState, status_code=status.HTTP_202_ACCEPTED)
async def retry_agent(
    agent_id: str, request: Request, decision: Decision = gate("home.agents.retry"),
    actor: Actor = Depends(current_actor),
) -> AgentState:
    setup = request.app.state.agent_setup
    row, seen = await asyncio.to_thread(partial(_for_change, agent_id, actor, decision, leaving=True))
    await audit_required(actor, decision, resource_type="agent", resource_id=row.agent_id, outcome=row.reason)
    if row.state != PENDING or row.reason in (REMOVED, ERASING):
        return _state(row)
    setup.close(row.agent_id)
    view = await asyncio.to_thread(_save, row, {"reason": None}, seen)
    setup.poke()
    return view


def _to_leave_or_return(
    session: Session, agent_id: str, actor: Actor, decision: Decision
) -> PersonalAgentRecord:
    """El agente, si `actor` puede eliminarlo o recuperarlo, con la escritura tomada."""
    row, seen = _for_change(agent_id, actor, decision)
    if row.user_id is not None and row.user_id == actor.user_id:
        raise deny(actor, decision, "own_agents", "agent", row.agent_id)
    if row.shared and more_agents(actor, None):  # afecta a todos, como crearlo
        raise deny(actor, decision, "agents_not_yours", "agent", row.agent_id)
    if row.user_id is not None and seen is not None:
        _lock_person(session, row.user_id, seen)
    else:
        write_lock(session)
    now = session.get(PersonalAgentRecord, row.agent_id)
    if now is None or (now.user_id, now.shared) != (row.user_id, row.shared):
        raise HTTPException(404, "agent_not_managed")
    return now


def _leave(agent_id: str, actor: Actor, decision: Decision, default: str | None) -> PersonalAgentRecord | None:
    """None si ya estaba eliminado: repetirlo no cambia la fecha."""
    with Session(get_engine()) as session:
        row = _to_leave_or_return(session, agent_id, actor, decision)
        if row.purge_at is not None:
            return None
        stays = departures.why_it_stays(session, row.agent_id, default)
        if stays is not None:
            raise HTTPException(409, stays.reason)
        departures.move_off(session, row.agent_id)
        departures.leave(row, departures.now() + departures.KEEP)
        session.add(row)
        add_audit(session, actor, decision, resource_type="agent", resource_id=row.agent_id)
        session.commit()
        session.refresh(row)
        session.expunge(row)
        return row


@router.delete("/agents/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_agent(
    agent_id: str, request: Request, decision: Decision = gate("home.agents.delete"),
    actor: Actor = Depends(current_actor),
) -> None:
    app = request.app
    # Sin saber cuál usa OpenClaw ahora por defecto no se elimina ninguno: 503.
    _, default, _ = await _orchestrator(app.state.agent_setup.agents())
    row = await asyncio.to_thread(_leave, agent_id, actor, decision, default)
    if row is None:
        return
    await close_person_events(app, row.user_id)
    app.state.agent_setup.poke()
    if not only_a_name(row):
        await departures.stop_turns(
            app.state.channel_hub, app.state.approvals, lambda c: c.agent.lower() == row.agent_id
        )


def _recover(agent_id: str, actor: Actor, decision: Decision) -> AgentState:
    with Session(get_engine()) as session:
        row = _to_leave_or_return(session, agent_id, actor, decision)
        if row.purge_at is None:
            return _state(row)
        if departures.now() >= row.purge_at:
            raise HTTPException(409, "too_late")
        if row.user_id is not None and of_person(session, row.user_id) is not None:
            raise HTTPException(409, "own_agent_exists")
        departures.come_back(row)
        session.add(row)
        session.flush()
        if row.user_id is not None:  # vuelve a ser el que le atiende
            _, m = _get(session, row.user_id)
            agents = _agents_of(m)
            if agents is not None and row.agent_id not in agents:
                m.allowed_agents = json.dumps([row.agent_id, *agents])
            m.agent = row.agent_id
            _only_its_own(session, m)
            session.add(m)
        add_audit(session, actor, decision, resource_type="agent", resource_id=row.agent_id)
        session.commit()
        return _state(row)


@router.post("/agents/{agent_id}/recover", response_model=AgentState, status_code=status.HTTP_202_ACCEPTED)
async def recover_agent(
    agent_id: str, request: Request, decision: Decision = gate("home.agents.recover"),
    actor: Actor = Depends(current_actor),
) -> AgentState:
    view = await asyncio.to_thread(_recover, agent_id, actor, decision)
    request.app.state.agent_setup.poke()
    return view


def _may_give_own(session: Session, user_id: str, actor: Actor) -> tuple[Any, Any, Any, Decision]:
    """Si `actor` puede dar a esa persona un agente propio: lo deniega (403/422) o devuelve lo leído."""
    user, m = _get(session, user_id)
    seen = _reach_of(session, m)
    decision = check(
        actor, ACTIONS["home.users.agent.create"],
        Resource("person", user_id, owner=m.role == OWNER, beyond=beyond(actor, seen)),
    )
    if actor.user_id == user_id:
        raise deny(actor, decision, "own_agents", "person", user_id)
    if m.role == OWNER:
        raise HTTPException(422, "owner_has_all_agents")
    return user, m, seen, decision


def _give_own(user_id: str, agent_id: str, body: OwnAgent, actor: Actor) -> UserResponse:
    with Session(get_engine()) as session:
        user, m, seen, decision = _may_give_own(session, user_id, actor)
        _lock_person(session, user_id, seen)
        if of_person(session, user_id) is not None:
            raise HTTPException(409, "own_agent_exists")
        try:
            row = reserve(session, agent_id, user_id, body.model, free=True, name=body.name,
                          tools=body.tools or closed_agents.ALL_GROUPS)
        except AgentTaken:
            raise HTTPException(409, "agent_name_taken") from None
        had = _agents_of(m)
        common = common_ids(session)
        agents = [agent_id, *(sorted(common) if had is None else (a for a in had if a in common))]
        m.agent, m.allowed_agents = agent_id, json.dumps(agents)
        session.add(m)
        # Un aparato con lista propia se quedaría sin ninguno.
        for device in session.exec(select(ClientRecord).where(
            ClientRecord.user_id == user_id, col(ClientRecord.allowed_agents).is_not(None)
        )).all():
            try:
                device.allowed_agents = json.dumps([*json.loads(device.allowed_agents or ""), agent_id])
            except (ValueError, TypeError):
                continue  # ilegible: ninguno, como hasta ahora
            session.add(device)
        add_audit(session, actor, decision, resource_type="person", resource_id=user_id,
                  detail={"was_agents": _agents_text(had), "agents": _agents_text(agents), "tools": row.tools})
        session.commit()
        return _view(session, user, m)


@router.post(
    "/users/{user_id}/agent", response_model=UserResponse, status_code=status.HTTP_201_CREATED,
    dependencies=[gate("home.users.agent.create")],
)
async def create_own_agent(
    user_id: str, body: OwnAgent, request: Request, actor: Actor = Depends(current_actor)
) -> UserResponse:
    def default_id() -> str:  # y antes de preguntar nada a OpenClaw, si puede (como el alta, `home_routes`)
        with Session(get_engine()) as session:
            return id_for(session, _may_give_own(session, user_id, actor)[0].username)

    setup = request.app.state.agent_setup
    free = await asyncio.to_thread(default_id)  # siempre: decide antes de preguntar nada a OpenClaw
    agent_id = (body.id or free).lower()
    await _free(setup, agent_id, body.model)
    view = await asyncio.to_thread(_give_own, user_id, agent_id, body, actor)
    await close_person_events(request.app, user_id)
    setup.poke()
    return view
