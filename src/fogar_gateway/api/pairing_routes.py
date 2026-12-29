"""pairing_routes.py
~~~~~~~~~~~~~~~~~~~
Descubrimiento y emparejamiento de clientes (#317).

Público, sin autenticación:
  GET    /.well-known/fogar-gateway  — «soy un Fogar»: servicio, versión, gateway_id (fijo) e
                                        instance_id (de este arranque), sin nombre
  POST   /pair                      — el cliente canjea un código (y pide sus scopes) y recibe su
                                       token (una sola vez) y los scopes concedidos. Con
                                       `installation_id`, el mismo aparato que la última vez

Administración (`home:admin`):
  POST   /home/pairing             — abre un código con la plantilla del cliente
  GET    /home/pairing             — códigos abiertos (sin el código)
  GET    /home/pairing/{id}        — state of one (open, used, expired, cancelled); `burned` is true
                                       when failed attempts at /pair cancelled it, not an admin
  DELETE /home/pairing/{id}        — lo anula

/pair va fuera de /v1 a propósito: /v1 es la API compatible con OpenAI y tiene su propia
autenticación. Sin aprobación automática por loopback: un proxy en el mismo host haría pasar
internet por 127.0.0.1. Contra quien intente adivinar basta la quema a los MAX_FAILED fallos (un
límite por IP no frena nada antes que ella y, tras el túnel, todo internet comparte IP). El
`/.well-known` no dice si hay códigos abiertos: sería el aviso para quemarlos. Ni el código ni la
clave van a los logs.
"""

import json
import logging
import secrets
import socket
from dataclasses import replace
from functools import partial
from typing import Any

from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlmodel import Session, select
from starlette.background import BackgroundTasks

from fogar_gateway._version import __version__
from fogar_gateway.api.deps import PUBLIC, current_actor, gate, request_trace_id
from fogar_gateway.api.home_routes import (
    _check_agent_consistency,
    check_household_scopes,
    check_pairing_touches,
    close_client_sessions,
    create_client_record,
    device_retired,
    device_view,
    free_name,
    more_agents,
    more_scopes,
    publish_device,
    retire_client,
    with_creator_agents,
)
from fogar_gateway.core.config import settings
from fogar_gateway.core.logging import fingerprint_key
from fogar_gateway.core.network import client_ip_for_log, origin_class
from fogar_gateway.db.database import get_db_session, write_lock
from fogar_gateway.db.models import DEFAULT_HOME_ID, ClientRecord, MembershipRecord, UserRecord
from fogar_gateway.models.admin_schemas import ClientCreate, PairingCreate, PairRequest
from fogar_gateway.services.audit import (
    AuditUnavailable,
    add_audit,
    audit_required_sync,
    audit_sync,
)
from fogar_gateway.services.auth import hash_key, new_key
from fogar_gateway.services.authz import ACTIONS, Actor, Decision, safe_authorize
from fogar_gateway.services.db_client import effective_scopes, person_agents
from fogar_gateway.services.pairing import InvalidCode, Pairing, PairingFull, PairingStore
from fogar_gateway.services.roles import custom_actions, custom_permissions, house_rules_of
from fogar_gateway.services.scopes import (
    DEFAULT_SCOPES,
    HA,
    HA_BRIDGE,
    MEMBER,
    SCREEN,
    SCREEN_PAIRING_SCOPES,
    normalize_scopes,
    to_list,
)

logger = logging.getLogger(__name__)

# Uno por arranque del proceso: confirma que una URL llega a *este* gateway. No es un secreto.
INSTANCE_ID: str = secrets.token_hex(8)

public_router = APIRouter(dependencies=[PUBLIC])
admin_router = APIRouter(prefix="/home/pairing")
_REDEEM = ACTIONS["pairing.redeem"]
_BURN = ACTIONS["pairing.burn"]


def gateway_name() -> str:
    return settings.GATEWAY_NAME or socket.gethostname()


def _ha_bridges(session: Session, home_id: str) -> list[ClientRecord]:
    """Los puentes de Home Assistant del hogar sin retirar. Solo los de verdad (con
    `homeassistant:bridge` guardado): un `ha` sin él es, p. ej., el token del agente de conversación de
    HA (`/v1`, 5.1) y no estorba al puente."""
    return list(session.exec(
        select(ClientRecord).where(
            ClientRecord.home_id == home_id,
            ClientRecord.client_type == HA,
            ClientRecord.user_id.is_(None),  # type: ignore[union-attr]
            ClientRecord.retired_at.is_(None),  # type: ignore[union-attr]
            # Los scopes se guardan como lista JSON: el nombre entre comillas es exacto.
            ClientRecord.scopes.contains(f'"{HA_BRIDGE}"'),  # type: ignore[attr-defined]
        )
    ).all())


def _retire_previous_ha(session: Session, new: ClientRecord) -> list[str]:
    """Emparejar un `ha` sustituye al anterior (solo hay un puente vivo, y /ws/ha rechaza con 4201
    a otro aparato): retira los `ha` del hogar anteriores a `new`, como `DELETE /home/devices/{id}`.
    Devuelve sus ids; quien llama corta sus sesiones (`device_retired`) en el event loop."""
    old = [rec for rec in _ha_bridges(session, new.home_id) if rec.id != new.id]
    for rec in old:
        retire_client(session, rec)
    return [rec.id for rec in old]


def _returning(session: Session, home_id: str, installation_id: str) -> ClientRecord | None:
    """El aparato del hogar de esa instalación, también retirado o desactivado: el código lo ha
    abierto quien puede dar de alta aparatos."""
    return session.exec(
        select(ClientRecord).where(
            ClientRecord.home_id == home_id,
            ClientRecord.user_id.is_(None),  # type: ignore[union-attr]
            ClientRecord.installation_id == installation_id,
        )
    ).first()


def _bring_back(rec: ClientRecord, template: dict[str, Any], scopes: frozenset[str], key: str) -> None:
    """El mismo aparato, emparejado otra vez: clave nueva y lo que fija el código. Conserva el nombre
    (quien abre el código no sabe cuál tiene) y los ajustes que el código no menciona."""
    fixed = {k: v for k, v in template.items() if k not in ("name", "scopes")}
    # Un código que solo dice el agente por defecto no quita el límite que tenía: vale el primero que
    # quepa en él, el del código o el de antes.
    allowed = fixed["allowed_agents"] if "allowed_agents" in fixed else json.loads(rec.allowed_agents or "null")
    if allowed is not None:
        inside = {a.lower() for a in allowed}
        fixed["default_agent"] = next(
            (a for a in (fixed.get("default_agent"), rec.default_agent) if a and a.lower() in inside), None
        )
    for field, value in fixed.items():
        setattr(rec, field, json.dumps(value) if isinstance(value, list) else value)
    rec.scopes = json.dumps(to_list(scopes))
    rec.key_hash = hash_key(key)
    rec.is_active = True
    rec.retired_at = None


def _opener_now(session: Session, opener: Actor) -> Actor | None:
    """Quien abrió el código, con lo que puede ahora; None si ya no está, o si el aparato desde el que
    lo abrió ya no es suyo, se retiró o se desactivó."""
    if opener.kind == "system":
        return opener
    user = session.get(UserRecord, opener.user_id)
    m = session.get(MembershipRecord, (opener.user_id, opener.home_id))
    if user is None or not user.is_active or m is None:
        return None
    scopes = opener.scopes
    if opener.device_id is not None:  # y el aparato desde el que lo abrió, con lo que puede hoy
        rec = session.get(ClientRecord, opener.device_id)
        if rec is None or not rec.is_active or rec.retired_at is not None or rec.user_id != user.id:
            return None
        scopes = effective_scopes(rec, m, custom_permissions(session, m))
    try:
        agents = person_agents(m)
    except ValueError:  # ilegible: no concede ninguno
        agents = []
    return replace(
        opener, role=m.role, actions=custom_actions(session, m), scopes=scopes,
        rules=house_rules_of(session, m.home_id, m),
        agents=None if agents is None else frozenset(a.lower() for a in agents),
    )


def _still_gives(now: Actor, scopes: frozenset[str], template: dict[str, Any]) -> bool:
    """¿Podría quien abrió el código abrirlo ahora? Si entre tanto pudo menos, su código no vale."""
    return now.kind == "system" or (
        safe_authorize(now, ACTIONS["pairing.open"]).effect == "allow"
        and not more_scopes(now, scopes)
        and not more_agents(now, template.get("allowed_agents"))
    )


def _store(request: Request) -> PairingStore:
    store: PairingStore = request.app.state.pairing
    return store


# ---------------------------------------------------------------------------
# Público
# ---------------------------------------------------------------------------


@public_router.get("/.well-known/fogar-gateway")
def well_known(request: Request) -> dict[str, Any]:
    return {
        "service": "fogar-gateway",
        "version": __version__,
        # Fijo (#472): el mismo tras reiniciar o cambiar de IP. Lo carga el lifespan de la BD.
        "gateway_id": request.app.state.gateway_id,
        "instance_id": INSTANCE_ID,
    }


@public_router.post("/pair", status_code=status.HTTP_201_CREATED, response_model=None)
def pair(
    body: PairRequest,
    request: Request,
    session: Session = Depends(get_db_session),
) -> dict[str, Any] | JSONResponse:
    offered = body.model_dump(include={"name", "client_type", "output_mode"}, exclude_none=True)
    granted: frozenset[str] = frozenset()
    replaced: list[str] = []
    back = was_retired = False

    key = new_key()  # se guarda solo su hash: esta es la única vez que existe en claro

    def create(item: Pairing) -> ClientRecord:
        nonlocal granted, back, was_retired
        template, pairing_id = item.template, item.id
        fields = {**offered, **template}  # manda lo que fijó el administrador
        # Lo pedido ∩ lo aprobado en el código (#410); sin pedir, lo aprobado.
        asked = template.get("scopes")
        if asked is not None:
            approved = normalize_scopes(asked)
        elif template.get("client_type") == SCREEN:
            approved = SCREEN_PAIRING_SCOPES  # una pantalla ofrece herramientas (#480)
        else:
            approved = DEFAULT_SCOPES
        opener = None
        if item.opened_by is not None:
            opener = _opener_now(session, item.opened_by)
            if opener is None or not _still_gives(opener, approved, template):
                raise InvalidCode
        granted = approved & normalize_scopes(body.scopes) if body.scopes is not None else approved
        fields["scopes"] = to_list(granted)
        fields.setdefault("name", f"{fields.get('client_type') or 'cliente'}-{secrets.token_hex(2)}")

        # La fila del canje va con el aparato que crea o recupera: sin ella, no hay aparato. Es un
        # `unknown` (del hogar, sin persona): dice con qué código entró.
        def redeemed(s: Session, rec: ClientRecord) -> None:
            add_audit(
                s,
                Actor(
                    "unknown", MEMBER, rec.home_id, None, rec.id, granted, "http",
                    request_trace_id(request),
                ),
                Decision("allow", None, _REDEEM.level, _REDEEM.id),
                resource_type="device", resource_id=rec.id,
                detail={"pairing_id": pairing_id, "origin": origin_class(request)},
            )

        def returning() -> ClientRecord | None:
            if body.installation_id is None:
                return None
            return _returning(session, DEFAULT_HOME_ID, body.installation_id)

        known = returning()
        if known is not None and known.retired_at is None and opener is not None:
            # Antes del candado: un «no» se audita por otra conexión.
            check_pairing_touches(session, opener, [known.id])
        write_lock(session)  # el nombre libre y el aparato que vuelve no cambian hasta el commit
        session.expire_all()  # lo leído antes del candado pudo cambiar
        known = returning()
        if known is not None:
            back, was_retired = True, known.retired_at is not None
            if was_retired:  # mientras no estaba, otro pudo tomar su nombre
                known.name = free_name(session, known.home_id, None, known.name)
            # `output_mode`: lo que sabe reproducir lo dice el aparato, también al volver.
            kept = {k: v for k, v in offered.items() if k == "output_mode"}
            _bring_back(known, {**kept, **template}, granted, key)
            check_household_scopes(granted, known.client_type)
            redeemed(session, known)
            session.add(known)
            session.commit()
            session.refresh(known)
            record = known
        else:
            fields["name"] = free_name(session, DEFAULT_HOME_ID, None, fields["name"])
            record = create_client_record(
                session,
                ClientCreate(**{**fields, "client_key": key}),
                installation_id=body.installation_id,
                on_add=redeemed,
            )
        # Solo si el tipo `ha` lo fijó el administrador y el aparato nuevo recibe de verdad el
        # puente: quien canjea un código sin tipo, o pide scopes sin él, no echa al HA vivo.
        if template.get("client_type") == HA and HA_BRIDGE in granted:
            replaced.extend(_retire_previous_ha(session, record))
        return record

    try:
        record = _store(request).redeem(body.code, create)
    except InvalidCode as e:
        # Never what was typed: for a code that is not valid only the origin is kept.
        who = Actor("unknown", MEMBER, None, None, None, frozenset(), "http", request_trace_id(request))
        origin = {"origin": origin_class(request)}
        # The audit rows are written after the response goes out (#340): a failure that burns the
        # open codes writes more rows than one that only counts, and doing it before answering
        # would make the burning attempt measurably slower (a timing oracle on the counter).
        rows = BackgroundTasks()
        rows.add_task(
            audit_sync, who, Decision("deny", "invalid_credential", _REDEEM.level, _REDEEM.id),
            detail=origin,
        )
        for burned_id in e.burned_ids:  # one row per code, so the admin can see which ones died
            rows.add_task(
                audit_sync, who, Decision("deny", "burned_by_failures", _BURN.level, _BURN.id),
                resource_type="pairing", resource_id=burned_id, detail=origin,
            )
        logger.warning(
            "Emparejamiento: código no válido desde %s%s",
            client_ip_for_log(request),
            "; anulados los códigos abiertos tras varios fallos" if e.burned else "",
        )
        # Same body as the HTTPException it replaces (that path would drop the background rows).
        return JSONResponse({"detail": "invalid or expired code"}, status_code=400, background=rows)
    logger.info(
        "Emparejamiento: cliente %s %s (fp=%s)",
        record.id, "emparejado otra vez" if back else "creado", fingerprint_key(key),
    )
    if back:  # la clave de antes ya no vale: fuera lo que siga abierto con ella
        from_thread.run_sync(close_client_sessions, request.app, record.id)
    for old_id in replaced:  # el puente viejo se cierra con 4200 y el nuevo entra
        logger.info("Emparejamiento: Home Assistant %s sustituido por %s", old_id, record.id)
        from_thread.run_sync(partial(device_retired, request.app, old_id, personal=False))
    publish_device(  # #473
        request.app, "device_updated" if back and not was_retired else "device_added",
        device_view(request.app, session, record),
    )
    return {
        "client_id": record.id,
        "name": record.name,
        "token": key,
        "scopes": to_list(granted),
        "gateway": {"name": gateway_name(), "version": __version__},
    }


# ---------------------------------------------------------------------------
# Administración
# ---------------------------------------------------------------------------


def _summary(item: Pairing) -> dict[str, Any]:
    return {
        "id": item.id,
        "state": item.state,
        "burned": item.burned,
        "expires_at": item.expires_at.isoformat(),
        "client_id": item.client_id,
        "client_name": item.client_name,
        "template": item.template,
    }


@admin_router.post("", status_code=status.HTTP_201_CREATED)
def open_pairing(
    body: PairingCreate,
    request: Request,
    decision: Decision = gate("pairing.open"),
    actor: Actor = Depends(current_actor),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    # Se valida aquí y no al canjear: un error tiene que salir en la CLI, no en la tele.
    body = with_creator_agents(actor, decision, body, "pairing")
    _check_agent_consistency(body.default_agent, body.allowed_agents)
    if body.scopes is not None:
        check_household_scopes(normalize_scopes(body.scopes), body.client_type)
        if body.client_type == HA and HA_BRIDGE in normalize_scopes(body.scopes):
            home_id = actor.home_id or DEFAULT_HOME_ID
            check_pairing_touches(session, actor, [rec.id for rec in _ha_bridges(session, home_id)])
    try:
        # Sin los null: no deben pisar lo que proponga el cliente (ni dejarlo sin nombre).
        template = body.model_dump(exclude_unset=True, exclude_none=True)
        item = _store(request).open(template, actor)
    except PairingFull:
        raise HTTPException(status_code=409, detail="too many open pairing codes") from None
    try:  # un código es la puerta de un aparato nuevo: sin rastro de quién lo abrió, no se abre
        audit_required_sync(actor, decision, resource_type="pairing", resource_id=item.id)
    except AuditUnavailable:
        _store(request).cancel(item.id)
        raise
    logger.info("Emparejamiento: código abierto (id=%s)", item.id)
    return {**_summary(item), "code": item.code}


@admin_router.get("", dependencies=[gate("pairing.list")])
def list_pairings(request: Request) -> list[dict[str, Any]]:
    return [_summary(p) for p in _store(request).list_open()]


@admin_router.get("/{pairing_id}", dependencies=[gate("pairing.read")])
def get_pairing(pairing_id: str, request: Request) -> dict[str, Any]:
    item = _store(request).get(pairing_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Pairing not found")
    return _summary(item)


@admin_router.delete("/{pairing_id}", status_code=status.HTTP_204_NO_CONTENT)
def cancel_pairing(
    pairing_id: str,
    request: Request,
    decision: Decision = gate("pairing.cancel"),
    actor: Actor = Depends(current_actor),
) -> Response:
    item = _store(request).get(pairing_id)
    if item is None or item.state != "open":  # nada que cancelar: sin cambio, sin fila
        raise HTTPException(status_code=404, detail="Pairing not found or not open")
    audit_required_sync(actor, decision, resource_type="pairing", resource_id=pairing_id)
    if not _store(request).cancel(pairing_id):
        raise HTTPException(status_code=404, detail="Pairing not found or not open")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
