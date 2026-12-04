"""
auth_routes.py
~~~~~~~~~~~~~~
Sesión de usuario (M20). Cada inicio de sesión es un **dispositivo personal**: una fila de
`clients` con `user_id`, cuya clave (el token del dispositivo, opaco, guardado con hash) se usa
como `Authorization: Bearer` aquí y como `token` en `/ws/stream`. Sin refresco ni acceso corto:
cada petición busca el token en la BD, así que retirar el dispositivo lo corta al momento.

  POST   /auth/login               — usuario + contraseña (+ los scopes que pide) → dispositivo
                                     personal, su token (una vez) y los scopes concedidos
  POST   /auth/logout              — retira el dispositivo de esta petición
  GET    /auth/me                  — quién soy: usuario, rol, hogar, este dispositivo (con sus
                                     scopes efectivos), los `levels` que puedo usar y mi
                                     dispositivo de avisos
  PATCH  /auth/me                  — elige mi dispositivo de avisos: uno de mis aparatos
                                     personales activos (`null` lo quita); cambia mi contraseña
                                     (`password` + `current_password`)
  GET    /auth/devices             — mis dispositivos con sesión
  DELETE /auth/devices/{id}        — retira uno de los míos; si no es el de esta petición, con
                                     `{"current_password"}` en el cuerpo

Todas son acciones `self.*` del registro de autorización (las que cambian algo, auditadas); `login`
es pública y apunta su propia fila.

Errores con código estable en `detail`: `insecure_transport` (403), `too_many_attempts` (429,
con `Retry-After`; el mismo limitador para el login y para `current_password`),
`invalid_credentials` (401), `not_authenticated` (401), `invalid_notify_device` (422),
`current_password_required` (422), `invalid_current_password` (403).
"""

import asyncio
import json
import logging
import math
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlmodel import Session, select

from fogar_gateway.api.deps import (
    PUBLIC,
    PersonalCaller,
    current_actor,
    current_caller,
    request_trace_id,
    require,
)
from fogar_gateway.api.home_routes import (
    close_client_sessions,
    create_client_record,
    device_retired,
    device_view,
    publish_device,
    retire_client,
)
from fogar_gateway.core.logging import fingerprint_key
from fogar_gateway.core.network import origin_class
from fogar_gateway.db.database import get_engine
from fogar_gateway.db.models import ClientRecord, HomeRecord, MembershipRecord, UserRecord
from fogar_gateway.models.admin_schemas import ClientCreate, CurrentPassword, LoginRequest, MeUpdate
from fogar_gateway.services.audit import add_audit, audit, audit_sync
from fogar_gateway.services.auth import (
    DUMMY_PASSWORD_HASH,
    LoginLimiter,
    hash_password,
    login_transport_ok,
    new_key,
    verify_password,
)
from fogar_gateway.services.authz import ACTIONS, Actor, Decision, usable_levels
from fogar_gateway.services.notify_device import INVALID_NOTIFY_DEVICE, personal_device_ok
from fogar_gateway.services.scopes import (
    DEFAULT_SCOPES,
    MEMBER,
    Scope,
    normalize_scopes,
    scope_cap,
    to_list,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth")
_LOGIN = ACTIONS["auth.login"]

def _user_view(user: UserRecord, membership: MembershipRecord) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "role": membership.role,
    }


def _device_view(rec: ClientRecord, current_id: str | None = None) -> dict[str, Any]:
    return {
        "id": rec.id,
        "name": rec.name,
        "client_type": rec.client_type,
        "created_at": rec.created_at,
        "last_seen_at": rec.last_seen_at,
        "is_active": rec.is_active,  # un administrador puede desactivarlo sin retirarlo
        # Lo que el dispositivo de avisos necesita para sonar (#407): la web marca el que no puede.
        "push_enabled": rec.push_enabled,
        "output_mode": json.loads(rec.output_mode) if rec.output_mode else None,
        "current": rec.id == current_id,
    }


def _limiter(request: Request) -> LoginLimiter:
    limiter: LoginLimiter = request.app.state.login_limiter
    return limiter


@router.post("/login", status_code=status.HTTP_201_CREATED, dependencies=[PUBLIC])
def login(body: LoginRequest, request: Request) -> dict[str, Any]:
    if not login_transport_ok(request):
        # Sin HTTPS, desde la LAN: la contraseña viajaría en claro.
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="insecure_transport")
    limiter = _limiter(request)
    peer = request.client.host if request.client else "?"
    username = body.username.lower()
    keys = (f"ip:{peer}", f"user:{username}")
    wait = limiter.retry_after(*keys)
    if wait > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too_many_attempts",
            headers={"Retry-After": str(math.ceil(wait))},
        )

    with Session(get_engine()) as session:
        user = session.exec(select(UserRecord).where(UserRecord.username == username)).first()
        # Siempre un scrypt, exista o no la cuenta: el tiempo no dice si existe.
        ok = verify_password(body.password, user.password_hash if user else DUMMY_PASSWORD_HASH)
        membership = session.exec(
            select(MembershipRecord).where(MembershipRecord.user_id == user.id)
        ).first() if user is not None else None
        if not ok or user is None or not user.is_active or membership is None:
            limiter.failed(*keys)
            # Sin el nombre: alguien puede teclear la contraseña en ese campo (y en la auditoría
            # solo queda el origen).
            logger.warning("Inicio de sesión fallido desde %s", peer)
            audit_sync(
                Actor("unknown", MEMBER, None, None, None, frozenset(), "http", request_trace_id(request)),
                Decision("deny", "invalid_credential", _LOGIN.level, _LOGIN.id),
                detail={"origin": origin_class(request)},
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_credentials"
            )
        limiter.succeeded(*keys)

        key = new_key()
        # Lo pedido ∩ el tope del rol (#410); sin pedir, lo mínimo para conversar.
        asked = normalize_scopes(body.scopes) if body.scopes is not None else DEFAULT_SCOPES
        granted = asked & scope_cap(user.id, membership.role)

        def person(rec: ClientRecord) -> Actor:  # quien inicia sesión, con lo que se le concede
            return Actor(
                "person", membership.role, rec.home_id, user.id, rec.id, granted, "http",  # type: ignore[arg-type]
                request_trace_id(request),
            )

        device = create_client_record(
            session,
            ClientCreate(
                name=body.device_name,
                client_type=body.client_type,
                client_key=key,
                scopes=cast(list[Scope], to_list(granted)),
            ),
            user_id=user.id,
            capabilities=body.capabilities,
            # La fila del inicio de sesión va con el aparato que crea (la credencial que se emite).
            on_add=lambda s, rec: add_audit(
                s, person(rec), Decision("allow", None, _LOGIN.level, _LOGIN.id),
                resource_type="device", resource_id=rec.id,
                detail={"origin": origin_class(request), "scopes_added": ",".join(sorted(granted))},
            ),
        )
        device.last_seen_at = datetime.now(UTC)  # acaba de entrar
        session.add(device)
        session.commit()
        session.refresh(device)
        home = session.get(HomeRecord, device.home_id)
        logger.info(
            "Inicio de sesión: usuario %s, dispositivo %s (fp=%s)",
            user.id, device.id, fingerprint_key(key),
        )
        publish_device(request.app, "device_added", device_view(request.app, device))  # #473
        return {
            "client_id": device.id,
            "token": key,
            "scopes": to_list(granted),
            "levels": list(usable_levels(person(device))),  # lo que la web enseña (como /auth/me)
            "user": _user_view(user, membership),
            "home": {"id": home.id, "name": home.name} if home else None,
        }


def _me(caller: PersonalCaller, levels: list[str]) -> dict[str, Any]:
    with Session(get_engine()) as session:
        home = session.get(HomeRecord, caller.device.home_id)
        device = session.get(ClientRecord, caller.device.id)
        # Leída aquí, no de `caller.membership`: un PATCH acaba de cambiarla.
        membership = session.get(MembershipRecord, (caller.user.id, caller.device.home_id))
    return {
        "user": _user_view(caller.user, caller.membership),
        "home": {"id": home.id, "name": home.name} if home else None,
        "device": _device_view(device, caller.device.id) if device else None,
        "scopes": to_list(caller.device.scopes),  # los efectivos de este aparato (#410)
        # Los niveles de acceso que puede usar (`read` < `operate` < `sensitive` < `manage`): el
        # panel obedece esto en vez de calcular «admin» por el rol.
        "levels": levels,
        "notify_client_id": membership.notify_client_id if membership else None,
    }


def _gate(action_id: str) -> Any:
    """La acción propia (`self.*`) de una ruta. Va después de `current_caller` en la firma: sin
    cuenta, 401 antes de que la acción deje fila."""
    return Depends(require(ACTIONS[action_id]))


async def _check_current_password(
    request: Request, caller: PersonalCaller, actor: Actor, action_id: str, given: str | None
) -> None:
    """La contraseña actual: solo por un transporte que no la lleve en claro (como el login), con el
    limitador y las llaves del login (un fallo cuenta contra los dos). Una equivocada deja un deny
    `invalid_credential` en la auditoría (alguien con un token robado probando contraseñas), sin lo
    que se teclee."""
    if not login_transport_ok(request):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="insecure_transport")
    if given is None:
        raise HTTPException(status_code=422, detail="current_password_required")
    limiter = _limiter(request)
    peer = request.client.host if request.client else "?"
    keys = (f"ip:{peer}", f"user:{caller.user.username.lower()}")
    wait = limiter.retry_after(*keys)
    if wait > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too_many_attempts",
            headers={"Retry-After": str(math.ceil(wait))},
        )
    # El intento cuenta antes de verificar (sin un `await` entre mirar la espera y contarlo): el scrypt
    # va en un hilo y, si no, las peticiones concurrentes pasarían todas con la cuenta a cero.
    limiter.failed(*keys)
    if not await asyncio.to_thread(verify_password, given, caller.user.password_hash):
        act = ACTIONS[action_id]
        await audit(
            actor, Decision("deny", "invalid_credential", act.level, act.id),
            resource_type="user", resource_id=caller.user.id, detail={"origin": origin_class(request)},
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid_current_password")
    limiter.succeeded(*keys)
    limiter.succeeded(*keys)


@router.get("/me")
def me(
    actor: Actor = Depends(current_actor),
    caller: PersonalCaller = Depends(current_caller),
    _: Decision = _gate("self.me.read"),
) -> dict[str, Any]:
    return _me(caller, list(usable_levels(actor)))


@router.patch("/me")
async def update_me(
    body: MeUpdate,
    request: Request,
    actor: Actor = Depends(current_actor),
    caller: PersonalCaller = Depends(current_caller),
    decision: Decision = _gate("self.me.update"),
) -> dict[str, Any]:
    """El dispositivo de avisos de la persona (#407): solo uno de sus aparatos personales activos;
    un aviso privado nunca suena en un aparato del hogar ni de otra persona. Y su contraseña: la
    nueva (`password`) exige la actual (`current_password`)."""
    patch = body.model_dump(exclude_unset=True)
    new_hash = None
    if (new_password := patch.get("password")) is not None:
        await _check_current_password(
            request, caller, actor, "self.me.update", patch.get("current_password")
        )
        new_hash = await asyncio.to_thread(hash_password, new_password)
    await asyncio.to_thread(_update_me, caller, patch, new_hash)
    # Lo que cambió, sin su valor: la contraseña es una credencial; el aviso, una elección.
    await audit(
        actor, decision, resource_type="user", resource_id=caller.user.id, outcome="ok",
        target="password" if new_hash is not None else "notify_device",
    )
    return await asyncio.to_thread(_me, caller, list(usable_levels(actor)))


def _update_me(caller: PersonalCaller, patch: dict[str, Any], new_hash: str | None) -> None:
    with Session(get_engine()) as session:
        if "notify_client_id" in patch:
            notify = patch["notify_client_id"]
            home_id = caller.device.home_id
            if notify is not None and not personal_device_ok(
                session, caller.user.id, home_id, notify
            ):
                raise HTTPException(status_code=422, detail=INVALID_NOTIFY_DEVICE)
            membership = session.get(MembershipRecord, (caller.user.id, home_id))
            if membership is None:  # dada de baja entre la auth y aquí
                raise HTTPException(status_code=401, detail="not_authenticated")
            membership.notify_client_id = notify
            session.add(membership)
        if new_hash is not None:
            user = session.get(UserRecord, caller.user.id)
            if user is None:  # dada de baja entre la auth y aquí
                raise HTTPException(status_code=401, detail="not_authenticated")
            user.password_hash = new_hash
            session.add(user)
        session.commit()


@router.get("/devices")
def my_devices(
    caller: PersonalCaller = Depends(current_caller), _: Decision = _gate("self.devices.list")
) -> list[dict[str, Any]]:
    with Session(get_engine()) as session:
        rows = session.exec(
            select(ClientRecord).where(
                ClientRecord.user_id == caller.user.id,
                ClientRecord.retired_at.is_(None),  # type: ignore[union-attr]
            )
        ).all()
    return [_device_view(r, caller.device.id) for r in rows]


def _retire_own(user_id: str, device_id: str) -> bool:
    with Session(get_engine()) as session:
        rec = session.get(ClientRecord, device_id)
        if rec is None or rec.user_id != user_id or rec.retired_at is not None:
            return False
        retire_client(session, rec)
        return True


@router.delete("/devices/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
async def retire_my_device(
    device_id: str,
    request: Request,
    body: CurrentPassword | None = None,
    actor: Actor = Depends(current_actor),
    caller: PersonalCaller = Depends(current_caller),
    decision: Decision = _gate("self.devices.retire"),
) -> None:
    # Retirar el de esta petición es cerrar sesión; retirar otro aparato (quitarle el acceso) exige
    # la contraseña actual: con solo un token robado no se echa a su dueño.
    if device_id != caller.device.id:
        await _check_current_password(
            request, caller, actor, "self.devices.retire", body.current_password if body else None
        )
    if not await asyncio.to_thread(_retire_own, caller.user.id, device_id):
        raise HTTPException(status_code=404, detail="Device not found")  # ajeno o inexistente
    await audit(actor, decision, resource_type="device", resource_id=device_id, outcome="ok")
    device_retired(request.app, device_id, personal=True)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    actor: Actor = Depends(current_actor),
    caller: PersonalCaller = Depends(current_caller),
    decision: Decision = _gate("self.logout"),
) -> None:
    if await asyncio.to_thread(_retire_own, caller.user.id, caller.device.id):
        device_retired(request.app, caller.device.id, personal=True)
    else:
        close_client_sessions(request.app, caller.device.id)
    await audit(actor, decision, resource_type="device", resource_id=caller.device.id, outcome="ok")
