"""
ha_rules_routes.py
~~~~~~~~~~~~~~~~~~
Las reglas de la casa: qué no puede tocar en Home Assistant cada persona o cada rol.

  GET    /home/ha/rules       — todas, con a quién alcanza hoy cada una
  GET    /home/ha/rules/reach — qué puede tocar hoy una persona o un rol (y además pide ver la casa)
  POST   /home/ha/rules       — una nueva: de una persona (`user_id`) o de un rol (`role`)
  DELETE /home/ha/rules/{id}

Qué significa cada una, en `services/ha/rules.py`. Ponerlas es cambiar lo que alguien puede, así que
piden el permiso «Roles» y siguen sus mismas reglas (`role_routes`): las de un administrador, solo un
dueño (403 `owner_only`); nadie toca las suyas (403 `own_role`) ni las de quien puede más (403
`beyond_you`), ni levanta una prohibición sin poder él mismo con la casa (403 `permissions_not_yours`).
Un dueño no tiene reglas (422 `owner_has_no_rules`). Valen en la siguiente petición."""

import asyncio
from datetime import datetime
from typing import Any, NamedTuple

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import false
from sqlmodel import Session, col, select

from fogar_gateway.api.deps import check, current_actor, gate, require_scope
from fogar_gateway.api.ha_control_routes import _entity, _error, _invalid, _parse, _unavailable
from fogar_gateway.api.home_routes import Reach, _get, _reach_of, beyond, close_client_events, deny
from fogar_gateway.api.role_routes import BUILTIN_NAMES, _holders, _permissions, _row
from fogar_gateway.db.database import get_engine, write_lock
from fogar_gateway.db.models import DEFAULT_HOME_ID, ClientRecord, HaRuleRecord, MembershipRecord
from fogar_gateway.services.audit import add_audit
from fogar_gateway.services.authz import ACTIONS, Actor, Decision, Resource
from fogar_gateway.services.authz.permissions import held, scopes_of
from fogar_gateway.services.ha import control, model, store
from fogar_gateway.services.ha.actions import CATALOG, available
from fogar_gateway.services.ha.home import HomeAssistantHome
from fogar_gateway.services.ha.policy import decide_entity, kind_of
from fogar_gateway.services.ha.rules import TARGETS
from fogar_gateway.services.roles import custom_actions, house_rules_of, permissions_of
from fogar_gateway.services.scopes import ADMIN, ADMIN_ROLES, HOME_READ, MEMBER, OWNER

router = APIRouter(prefix="/home/ha/rules", tags=["home-assistant"], dependencies=[Depends(require_scope(HOME_READ))])

MAX_RULES = 500
_WRITE = ACTIONS["home.roles.write"]
_FIELDS = ("entity_id", "device_id", "area_id", "domain")


class RuleRequest(BaseModel):
    """`registry_id` no se admite: el id interno de una entidad sale de la copia, nunca de quien llama."""

    model_config = ConfigDict(extra="forbid", strict=True)

    user_id: str | None = Field(default=None, max_length=64)
    role: str | None = Field(default=None, max_length=64)  # `admin`, `member` o el id de uno propio
    target: str = Field(max_length=32)
    entity_id: str | None = Field(default=None, max_length=255)
    device_id: str | None = Field(default=None, max_length=255)
    area_id: str | None = Field(default=None, max_length=255)
    domain: str | None = Field(default=None, max_length=32)
    effect: str = Field(max_length=32)


class RuleResponse(BaseModel):
    id: str
    user_id: str | None
    role: str | None
    target: str
    entity_id: str | None
    registry_id: str | None
    device_id: str | None
    area_id: str | None
    domain: str | None
    effect: str
    created_at: datetime
    people: list[str]  # a quién alcanza hoy; un dueño, nunca
    household: bool  # y a los aparatos y las conversaciones del hogar (el rol Miembro)


class _Subject(NamedTuple):
    """De quién es la regla: una persona o un rol."""

    user_id: str | None
    role: str | None

    def __str__(self) -> str:
        return f"person:{self.user_id}" if self.user_id else f"role:{self.role}"


def _subject(r: HaRuleRecord) -> _Subject:
    return _Subject(r.user_id, r.role_id or r.builtin)


def _people(session: Session, who: _Subject) -> list[MembershipRecord]:
    """A quién toca. 404 si no existe."""
    if who.user_id is not None:
        return [_get(session, who.user_id)[1]]
    assert who.role is not None
    _row(session, who.role)
    return _holders(session, who.role)


def _reached(session: Session, who: _Subject) -> dict[str, Reach]:
    """Lo mismo, con hasta dónde llega cada una."""
    return {m.user_id: _reach_of(session, m) for m in _people(session, who)}


def _view(session: Session, r: HaRuleRecord) -> RuleResponse:
    who = _subject(r)
    return RuleResponse(
        **r.model_dump(exclude={"home_id", "role_id", "builtin"}), role=who.role,
        people=[m.user_id for m in _people(session, who) if m.role != OWNER],
        household=who.role == MEMBER,
    )


def _text(r: HaRuleRecord) -> str:
    values = [v for f in _FIELDS if (v := getattr(r, f)) is not None]
    return f"{r.effect} {r.target}" + (f":{'/'.join(values)}" if values else "")


def _personal(home: HomeAssistantHome, viewer: Actor) -> set[str]:
    """Los `entity_id` y `registry_id` personales de la copia (`model.is_personal`), para quien no es la
    máquina: una regla sobre uno (solo la pone la máquina) no existe para los demás, como la propia
    entidad, tampoco si HA le cambió el `entity_id` después."""
    if kind_of(viewer) == "machine" or home.status != "ready":
        return set()  # shortcut: sin la copia lista no se sabe; el nombre de una regla así se vería
    return {i for e in home.entities() if model.is_personal(e) for i in (e["entity_id"], e["registry_id"]) if i}


@router.get("", dependencies=[gate("home.roles.read")])
def list_rules(request: Request, viewer: Actor = Depends(current_actor)) -> dict[str, list[RuleResponse]]:
    hidden = _personal(request.app.state.ha_home, viewer)
    with Session(get_engine()) as session:
        rows = session.exec(
            select(HaRuleRecord).where(HaRuleRecord.home_id == DEFAULT_HOME_ID)
            .order_by(col(HaRuleRecord.created_at), col(HaRuleRecord.id))
        ).all()
        return {"rules": [_view(session, r) for r in rows if not {r.entity_id, r.registry_id} & hidden]}


def _decide(session: Session, actor: Actor, who: _Subject, rule_id: str | None, *, loosens: bool) -> Decision:
    """Si `actor` puede cambiar las reglas de `who`, con la escritura ya tomada al volver."""
    seen = _reached(session, who)
    permissions = frozenset[str]() if who.role is None else _permissions(who.role, _row(session, who.role))
    own = actor.user_id in seen and seen[actor.user_id].role != OWNER
    # Las de un administrador las cambia un dueño, como su rol; las propias dicen `own_role`.
    person = seen.get(who.user_id or "")
    protected = who.role == ADMIN or (person is not None and (person.role == OWNER or (person.role == ADMIN and not own)))
    decision = check(actor, _WRITE, Resource(
        "person", who.user_id, owner=protected,
        beyond=not own and (any(beyond(actor, r) for r in seen.values()) or not permissions <= held(actor)),
    ))
    if own:
        raise deny(actor, decision, "own_role", "ha_rule", rule_id)
    if loosens and "house.control" not in held(actor):
        raise deny(actor, decision, "permissions_not_yours", "ha_rule", rule_id)
    # A quien se miró para decidir tiene que seguir igual: un deny se apunta antes de tomar la escritura.
    write_lock(session)
    session.expire_all()
    if _reached(session, who) != seen or (
        who.role is not None and _permissions(who.role, _row(session, who.role)) != permissions
    ):
        raise HTTPException(status_code=409, detail="role_changed")
    return decision


def _devices(session: Session, who: _Subject) -> list[str]:
    """Los aparatos a los que cortar `/events`: los de su gente y, si es el rol Miembro, los del hogar."""
    household = col(ClientRecord.user_id).is_(None) if who.role == MEMBER else false()
    mine = col(ClientRecord.user_id).in_([m.user_id for m in _people(session, who)])
    return list(session.exec(select(ClientRecord.id).where(
        ClientRecord.home_id == DEFAULT_HOME_ID, col(ClientRecord.retired_at).is_(None), mine | household
    )).all())


def _finish(
    session: Session, actor: Actor, decision: Decision, r: HaRuleRecord, sign: str
) -> None:
    add_audit(session, actor, decision, resource_type="ha_rule", resource_id=r.id,
              target=f"{sign}{_text(r)}", detail={"subject": str(_subject(r))})
    session.commit()


def _create(actor: Actor, who: _Subject, row: HaRuleRecord) -> tuple[RuleResponse, list[str]]:
    with Session(get_engine()) as session:
        if who.role == OWNER or (who.user_id is not None and _get(session, who.user_id)[1].role == OWNER):
            raise HTTPException(status_code=422, detail="owner_has_no_rules")
        decision = _decide(session, actor, who, None, loosens=row.effect == "allow")
        rows = session.exec(select(HaRuleRecord).where(HaRuleRecord.home_id == DEFAULT_HOME_ID)).all()

        def key(r: HaRuleRecord) -> tuple[Any, ...]:
            return _subject(r), r.target, r.registry_id or r.entity_id, r.device_id, r.area_id, r.domain

        if key(row) in {key(r) for r in rows}:
            raise HTTPException(status_code=409, detail="rule_exists")
        if len(rows) >= MAX_RULES:
            raise HTTPException(status_code=409, detail="too_many_rules")
        session.add(row)
        session.flush()
        _finish(session, actor, decision, row, "+")
        return _view(session, row), _devices(session, who)


def _delete(actor: Actor, rule_id: str, hidden: set[str]) -> list[str]:
    with Session(get_engine()) as session:
        row = session.get(HaRuleRecord, rule_id)
        if row is None or {row.entity_id, row.registry_id} & hidden:
            raise _error(404, "rule_not_found")
        who = _subject(row)
        decision = _decide(session, actor, who, rule_id, loosens=row.effect != "allow")
        row = session.get(HaRuleRecord, rule_id)
        if row is None:  # otro la quitó entre medias
            raise _error(404, "rule_not_found")
        session.delete(row)
        _finish(session, actor, decision, row, "-")
        return _devices(session, who)


class ReachResponse(BaseModel):
    can: list[str]  # alguna de sus acciones, aunque pida confirmar
    cannot: list[str]
    restricted: bool  # tiene alguna prohibición: tampoco escenas, grupos ni enchufes
    speaks: bool  # sus reglas le dejan escribir en las conversaciones del hogar


def _someone(who: _Subject) -> Actor:
    """La persona, o cualquiera con ese rol, desde un aparato que no le recorta nada."""
    with Session(get_engine()) as session:
        if who.user_id is not None:
            m = _get(session, who.user_id)[1]
        else:
            assert who.role is not None
            _row(session, who.role)
            builtin = who.role in BUILTIN_NAMES
            m = MembershipRecord(user_id="", home_id=DEFAULT_HOME_ID, role=who.role if builtin else MEMBER,  # type: ignore[arg-type]
                                 role_id=None if builtin else who.role)
        return Actor(
            "person", m.role if m.role in ADMIN_ROLES else MEMBER,
            DEFAULT_HOME_ID, who.user_id, None, scopes_of(permissions_of(session, m)), "http", "",
            actions=custom_actions(session, m), rules=house_rules_of(session, DEFAULT_HOME_ID, m),
        )


@router.get("/reach", dependencies=[gate("home.roles.read"), gate("ha.home.read")])
async def get_reach(
    request: Request, user_id: str | None = None, role: str | None = None, viewer: Actor = Depends(current_actor)
) -> ReachResponse:
    if (user_id is None) == (role is None):
        raise _invalid("subject", "choice")
    home: HomeAssistantHome = request.app.state.ha_home
    who = await asyncio.to_thread(_someone, _Subject(user_id, role))
    overrides = await asyncio.to_thread(store.overrides, DEFAULT_HOME_ID)
    if home.status != "ready":
        raise _unavailable(home)
    limited = kind_of(viewer) == "limited"
    personal_too = kind_of(viewer) == "machine"  # lo personal, solo la máquina (como `/controls`)
    can: list[str] = []
    cannot: list[str] = []
    for entity in home.entities():
        entity_id, exposed = entity["entity_id"], control.exposed(entity)
        specs = available(entity)
        if not specs or (limited and exposed is not True) or (not personal_too and model.is_personal(entity)):
            continue  # como en `/controls`
        allowed = any(decide_entity(who, s, entity, exposed, overrides.get(entity_id)).kind != "deny" for s in specs)
        (can if allowed else cannot).append(entity_id)
    return ReachResponse(
        can=sorted(can), cannot=sorted(cannot), restricted=who.rules is not None and who.rules.restricted,
        speaks=who.rules is None or who.rules.speaks,
    )


def _wanted(home: HomeAssistantHome, body: RuleRequest, personal_too: bool) -> HaRuleRecord:
    """La fila que se pide, o 422 con el campo que falla: nada que no exista, que daría falsa seguridad."""
    if (body.user_id is None) == (body.role is None):
        raise _invalid("subject", "choice")
    if body.effect not in ("allow", "deny"):
        raise _invalid("effect", "choice")
    fields = {f: v for f in _FIELDS if (v := getattr(body, f)) is not None}
    if fields.keys() != TARGETS.get(body.target):
        raise _invalid("target", "choice")
    if body.domain is not None and body.domain not in CATALOG:
        raise _invalid("domain", "choice")
    registry_id = None
    if body.entity_id is not None:
        entity = _entity(home, body.entity_id)
        if not personal_too and model.is_personal(entity):
            raise _error(404, "entity_not_found")  # como `PUT /home/ha/policies`: no existe para quien no es la máquina
        registry_id = entity["registry_id"]
    elif body.device_id is not None or body.area_id is not None:
        copy = home.snapshot(personal=personal_too)  # los aparatos personales, solo para la máquina
        if copy is None:
            raise _unavailable(home)
        if body.device_id is not None and body.device_id not in {d["id"] for d in copy["devices"]}:
            raise _invalid("device_id", "choice")
        if body.area_id is not None and body.area_id not in {a["area_id"] for a in copy["areas"]}:
            raise _invalid("area_id", "choice")
    builtin = body.role if body.role in BUILTIN_NAMES else None
    return HaRuleRecord(
        user_id=body.user_id, builtin=builtin, role_id=None if builtin else body.role,
        target=body.target, effect=body.effect, registry_id=registry_id, **fields,
    )


def _cut(app: FastAPI, devices: list[str]) -> None:
    for device_id in devices:  # el panel rehace sus controles con lo que puede ahora
        close_client_events(app, device_id)


@router.post(
    "", response_model=RuleResponse, status_code=status.HTTP_201_CREATED, dependencies=[gate("home.roles.write")]
)
async def create_rule(request: Request, actor: Actor = Depends(current_actor)) -> RuleResponse:
    body = _parse(RuleRequest, await request.body())
    row = _wanted(request.app.state.ha_home, body, kind_of(actor) == "machine")
    view, devices = await asyncio.to_thread(_create, actor, _Subject(body.user_id, body.role), row)
    _cut(request.app, devices)
    return view


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[gate("home.roles.write")])
async def delete_rule(rule_id: str, request: Request, actor: Actor = Depends(current_actor)) -> None:
    hidden = _personal(request.app.state.ha_home, actor)
    _cut(request.app, await asyncio.to_thread(_delete, actor, rule_id, hidden))
