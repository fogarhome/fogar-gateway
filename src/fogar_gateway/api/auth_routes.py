"""
auth_routes.py
~~~~~~~~~~~~~~
Sesión de usuario (M20). Cada inicio de sesión es un **dispositivo personal**: una fila de
`clients` con `user_id`, cuya clave (el token del dispositivo, opaco, guardado con hash) se usa
como `Authorization: Bearer` aquí y como `token` en `/ws/stream`. Sin refresco ni acceso corto:
cada petición busca el token en la BD, así que retirar el dispositivo lo corta al momento.

  POST   /auth/login               — usuario + contraseña (+ los scopes que pide) → dispositivo
                                     personal, su token (una vez) y los scopes concedidos. Con
                                     `installation_id`, el mismo aparato que la última vez
  POST   /auth/logout              — retira el dispositivo de esta petición
  GET    /auth/me                  — quién soy: usuario, rol, hogar, este dispositivo (con sus
                                     scopes efectivos), los `levels` que puedo usar, mi
                                     dispositivo de avisos y las `features` de este gateway
  PATCH  /auth/me                  — elige mi dispositivo de avisos: uno de mis aparatos
                                     personales activos (`null` lo quita)
  PUT    /auth/me/password         — cambia mi contraseña, con la actual; mis aparatos siguen dentro,
                                     salvo si era provisional: entonces solo sigue este
  GET    /auth/devices             — mis dispositivos con sesión
  DELETE /auth/devices/{id}        — retira uno de los míos; si no es el de esta petición, con
                                     `{"current_password"}` en el cuerpo

Todas son acciones `self.*` del registro de autorización (las que cambian algo, auditadas); `login`
es pública y apunta su propia fila.

Errores con código estable en `detail`: `insecure_transport` (403), `too_many_attempts` (429,
con `Retry-After`; el mismo limitador para el login y para `current_password`),
`invalid_credentials` (401), `not_authenticated` (401), `invalid_notify_device` (422),
`current_password_required` (422), `invalid_current_password` (403), `password_change_required` (403:
la contraseña la puso otra persona; se entra mandando además `new_password`),
`password_change_on_device` (403: una de antes de 5.40 en una cuenta ya usada; se cambia desde un aparato
suyo con `PUT /auth/me/password`, o la máquina pone una provisional), `password_unchanged` (422).
"""

import asyncio
import json
import logging
import math
import threading
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, cast

from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlmodel import Session, select

from fogar_gateway.api.deps import (
    PUBLIC,
    PersonalCaller,
    current_actor,
    current_caller,
    gate,
    request_trace_id,
)
from fogar_gateway.api.home_routes import (
    close_client_sessions,
    create_client_record,
    device_retired,
    device_view,
    free_name,
    publish_device,
    retire_client,
)
from fogar_gateway.core.logging import fingerprint_key
from fogar_gateway.core.network import origin_class
from fogar_gateway.db.database import get_engine, write_lock
from fogar_gateway.db.models import ClientRecord, HomeRecord, MembershipRecord, UserRecord
from fogar_gateway.models.admin_schemas import (
    ClientCreate,
    CurrentPassword,
    LoginRequest,
    MeUpdate,
    OwnPasswordSet,
)
from fogar_gateway.services.attachments import LIMITS
from fogar_gateway.services.audit import add_audit, audit, audit_sync
from fogar_gateway.services.auth import (
    DUMMY_PASSWORD_HASH,
    LoginLimiter,
    hash_key,
    hash_password,
    login_transport_ok,
    new_key,
    verify_password,
)
from fogar_gateway.services.authz import ACTIONS, Actor, Decision, usable_levels
from fogar_gateway.services.authz.permissions import actions_of, usable
from fogar_gateway.services.db_client import effective_scopes
from fogar_gateway.services.notify_device import (
    INVALID_NOTIFY_DEVICE,
    personal_device_ok,
    shown_choice,
)
from fogar_gateway.services.roles import custom_permissions, house_rules_of
from fogar_gateway.services.scopes import (
    DEFAULT_SCOPES,
    MEMBER,
    OWNER,
    Scope,
    normalize_scopes,
    scope_cap,
    to_list,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth")
_LOGIN = ACTIONS["auth.login"]
_CHANGE = ACTIONS["self.password.set"]

# Lo que admite este gateway y otro más antiguo no (`features` de `/auth/me`), en orden alfabético.
# Nombres estables: una app los busca para saber si puede ofrecerlo.
FEATURES = (
    "attachments",
    "conversation_archive",
    "conversation_delete",
    "own_password",
    "reply_attachments",
)


def _user_view(user: UserRecord, membership: MembershipRecord) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "role": membership.role,
        "role_id": membership.role_id,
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


def _returning_device(
    session: Session, user_id: str, installation_id: str
) -> ClientRecord | None:
    """El aparato de esta persona en esa instalación, si puede volver: sigue activo o se retiró
    (cerró sesión o lo quitaron de una lista). El que un admin desactivó se queda como está, sin el id: quien entra recibe un aparato
    nuevo, como sin `installation_id`. Deja tomada la escritura (dos logins a la vez van en serie)."""
    write_lock(session)
    rec = session.exec(
        select(ClientRecord).where(
            ClientRecord.user_id == user_id, ClientRecord.installation_id == installation_id
        )
    ).first()
    if rec is not None and rec.retired_at is None and not rec.is_active:
        rec.installation_id = None
        session.add(rec)
        session.flush()  # antes del alta: el índice es único
        return None
    return rec


def _chosen_password(user: UserRecord, body: LoginRequest) -> str | None:
    """El hash de la que elige al entrar, si la que trae la puso otra persona (ya comprobada). 403 si aún
    no la elige, o si es de antes de 5.40 en una cuenta ya usada: quien la puso no puede adelantarse."""
    if user.must_change_password is None:
        return None
    if user.must_change_password != "at_login":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="password_change_on_device")
    if body.new_password is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="password_change_required")
    if body.new_password == body.password:
        raise HTTPException(status_code=422, detail="password_unchanged")
    return hash_password(body.new_password)


def _choose(session: Session, user: UserRecord, seen: str, chosen: str, actor: Actor) -> list[str] | None:
    """Guarda la que elige y retira sus otros aparatos: quien conociera la provisional pudo entrar antes.
    None si otra petición la cambió entre medias (dos a la vez: elige una sola)."""
    write_lock(session)
    session.refresh(user)
    if user.must_change_password != "at_login" or user.password_hash != seen:
        session.rollback()
        return None
    user.password_hash, user.must_change_password = chosen, None
    session.add(user)
    add_audit(session, actor, Decision("allow", None, _CHANGE.level, _CHANGE.id),
              resource_type="user", resource_id=user.id)
    retired = _retire_others(session, user.id, keep=None)
    session.commit()
    return retired


def _retire_others(session: Session, user_id: str, keep: str | None) -> list[str]:
    """Retira, en la transacción del cambio, los aparatos de la persona menos `keep`; sus sesiones las
    corta quien llama (`device_retired`) tras el commit."""
    others = [rec for rec in session.exec(select(ClientRecord).where(
        ClientRecord.user_id == user_id, ClientRecord.retired_at.is_(None),  # type: ignore[union-attr]
    )).all() if rec.id != keep]
    for rec in others:
        retire_client(session, rec, commit=False)
    return [rec.id for rec in others]


_ACCOUNTS: dict[str, threading.Lock] = {}


def _one_at_a_time(username: str) -> threading.Lock:
    """Los inicios de sesión de un mismo nombre, de uno en uno (hay un solo proceso por BD): así el
    freno cuenta cada intento antes de comprobar el siguiente, y varios aciertos a la vez no se frenan."""
    # shortcut: un cerrojo por nombre tecleado y sin barrido, como `LoginLimiter`; basta para un hogar.
    return _ACCOUNTS.setdefault(username, threading.Lock())  # `setdefault` es atómico con el GIL


def _too_many(wait: float) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="too_many_attempts",
        headers={"Retry-After": str(math.ceil(wait))},
    )


def _account_failed(user_id: str, limiter: LoginLimiter) -> None:
    """Un fallo más contra esa cuenta, en su fila: quien puede reiniciar el gateway no vuelve a tener
    intentos libres contra la contraseña de otra persona."""
    with Session(get_engine()) as session:
        write_lock(session)
        user = session.get(UserRecord, user_id)
        if user is None:
            return
        user.failed_logins += 1
        wait = limiter.wait_for(user.failed_logins)
        user.login_blocked_until = datetime.now(UTC) + timedelta(seconds=wait) if wait else None
        session.add(user)
        session.commit()


def _account_ok(user_id: str) -> None:
    """La contraseña acertó: el freno guardado de esa cuenta, a cero."""
    with Session(get_engine()) as session:
        write_lock(session)
        user = session.get(UserRecord, user_id)
        if user is not None and user.failed_logins:
            user.failed_logins, user.login_blocked_until = 0, None
            session.add(user)
            session.commit()


def _blocked_for(user: UserRecord) -> float:
    """Los segundos que le quedan al freno guardado de esa cuenta (0: ninguno)."""
    until = user.login_blocked_until
    if until is None:
        return 0.0
    return max(0.0, (until.replace(tzinfo=until.tzinfo or UTC) - datetime.now(UTC)).total_seconds())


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
        raise _too_many(wait)

    with _one_at_a_time(username), Session(get_engine()) as session:
        user = session.exec(select(UserRecord).where(UserRecord.username == username)).first()
        if user is not None and (wait := _blocked_for(user)) > 0:
            raise _too_many(wait)
        seen = user.password_hash if user else DUMMY_PASSWORD_HASH
        # Siempre un scrypt, exista o no la cuenta: el tiempo no dice si existe.
        ok = verify_password(body.password, seen)
        membership = session.exec(
            select(MembershipRecord).where(MembershipRecord.user_id == user.id)
        ).first() if user is not None else None
        if not ok or user is None or not user.is_active or membership is None:
            limiter.failed(*keys)
            if user is not None:
                _account_failed(user.id, limiter)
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
        if user.failed_logins:
            user.failed_logins, user.login_blocked_until = 0, None
            session.add(user)
            session.commit()
        chosen = _chosen_password(user, body)
        retired: list[str] = []
        if chosen is not None:
            changed = _choose(session, user, seen, chosen, Actor(
                "person", membership.role, membership.home_id, user.id, None, frozenset(), "http",
                request_trace_id(request),
            ))
            if changed is None:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_credentials")
            retired = changed

        key = new_key()
        # Lo pedido ∩ el tope del rol (#410); sin pedir, lo mínimo para conversar.
        asked = normalize_scopes(body.scopes) if body.scopes is not None else DEFAULT_SCOPES
        # Se guarda lo pedido (hasta donde llega una persona) y se recorta por su rol en cada
        # petición: si mañana puede más, no tiene que volver a entrar.
        stored = asked & scope_cap(user.id, OWNER)
        permissions = custom_permissions(session, membership)
        rules = house_rules_of(session, membership.home_id, membership)

        def person(rec: ClientRecord) -> Actor:  # quien inicia sesión, con lo que puede ahora
            return Actor(
                "person", membership.role, rec.home_id, user.id, rec.id,
                effective_scopes(rec, membership, permissions), "http", request_trace_id(request),
                actions=None if permissions is None else actions_of(permissions), rules=rules,
            )

        def record(s: Session, rec: ClientRecord) -> None:
            # La fila del inicio de sesión va con el aparato (la credencial que se emite).
            add_audit(
                s, person(rec), Decision("allow", None, _LOGIN.level, _LOGIN.id),
                resource_type="device", resource_id=rec.id,
                detail={"origin": origin_class(request), "scopes_added": ",".join(sorted(person(rec).scopes))},
            )

        known = (
            _returning_device(session, user.id, body.installation_id)
            if body.installation_id is not None else None
        )
        added = known is None or known.retired_at is not None
        if known is None:
            device = create_client_record(
                session,
                ClientCreate(
                    name=free_name(session, membership.home_id, user.id, body.device_name),
                    client_type=body.client_type,
                    client_key=key,
                    scopes=cast(list[Scope], to_list(stored)),
                ),
                user_id=user.id,
                capabilities=body.capabilities,
                installation_id=body.installation_id,
                on_add=record,
            )
        else:
            # Solo la credencial y lo que dice el login. El nombre no: no se sabe si lo puso un admin,
            # y lo que un admin ajustó (agentes, voz, avisos, herramientas) sigue igual.
            device = known
            device.key_hash = hash_key(key)
            device.scopes = json.dumps(to_list(stored))
            if device.retired_at is not None:  # mientras no estaba, otro pudo tomar su nombre
                device.name = free_name(session, device.home_id, user.id, device.name)
            device.is_active = True
            device.retired_at = None
            if body.capabilities is not None:
                device.capabilities = json.dumps(body.capabilities)
            record(session, device)
        device.last_seen_at = datetime.now(UTC)  # acaba de entrar
        session.add(device)
        session.commit()
        session.refresh(device)
        if known is not None:  # la clave de antes ya no vale: fuera lo que siga abierto con ella
            from_thread.run_sync(close_client_sessions, request.app, device.id)
        for old in retired:
            if old != device.id:
                from_thread.run_sync(partial(device_retired, request.app, old, personal=True))
        home = session.get(HomeRecord, device.home_id)
        logger.info(
            "Inicio de sesión: usuario %s, dispositivo %s (fp=%s)",
            user.id, device.id, fingerprint_key(key),
        )
        publish_device(  # #473
            request.app, "device_added" if added else "device_updated", device_view(request.app, session, device)
        )
        who = person(device)
        return {
            "client_id": device.id,
            "token": key,
            "scopes": to_list(who.scopes),
            "levels": list(usable_levels(who)),  # lo que la web enseña (como /auth/me)
            "permissions": usable(who),
            "user": _user_view(user, membership),
            "home": {"id": home.id, "name": home.name} if home else None,
        }


def _me(caller: PersonalCaller, actor: Actor) -> dict[str, Any]:
    with Session(get_engine()) as session:
        home = session.get(HomeRecord, caller.device.home_id)
        device = session.get(ClientRecord, caller.device.id)
        # Leída aquí, no de `caller.membership`: un PATCH acaba de cambiarla.
        membership = session.get(MembershipRecord, (caller.user.id, caller.device.home_id))
        notify = shown_choice(session, membership.notify_client_id if membership else None)
    return {
        "user": _user_view(caller.user, caller.membership),
        "home": {"id": home.id, "name": home.name} if home else None,
        "device": _device_view(device, caller.device.id) if device else None,
        "scopes": to_list(caller.device.scopes),  # los efectivos de este aparato (#410)
        # Los niveles de acceso que puede usar (`read` < `operate` < `sensitive` < `manage`): el
        # panel obedece esto en vez de calcular «admin» por el rol.
        "levels": list(usable_levels(actor)),
        # Lo mismo, permiso a permiso: con un rol propio, un nivel solo sale si lo tiene entero.
        "permissions": usable(actor),
        "notify_client_id": notify,
        "features": list(FEATURES),
        "attachment_limits": LIMITS,
    }


def _verify_current(caller: PersonalCaller, given: str, limiter: LoginLimiter) -> tuple[bool, float]:
    """`(acierta, espera)` con el freno guardado de la cuenta, de uno en uno con su login (`_one_at_a_time`):
    la fila se relee aquí, así que ni un reinicio ni muchas peticiones a la vez dan intentos libres."""
    with _one_at_a_time(caller.user.username.lower()):
        with Session(get_engine()) as session:
            user = session.get(UserRecord, caller.user.id)
            wait = _blocked_for(user) if user is not None else 0.0
            failed = user.failed_logins if user is not None else 0
        if user is None or wait > 0:
            return False, wait
        # Contra la que se vio al autenticar: si otro la cambió entre medias, `_set_own_password` lo nota.
        ok = verify_password(given, caller.user.password_hash)
        if not ok:
            _account_failed(caller.user.id, limiter)
        elif failed:
            _account_ok(caller.user.id)
        return ok, 0.0


async def _check_current_password(
    request: Request, caller: PersonalCaller, actor: Actor, action_id: str, given: str | None
) -> None:
    """La contraseña actual: solo por un transporte que no la lleve en claro (como el login), con el
    limitador y las llaves del login y el freno guardado en la cuenta (un fallo cuenta contra los dos,
    también tras un reinicio). Una equivocada deja un deny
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
        raise _too_many(wait)
    # El intento cuenta antes de verificar (sin un `await` entre mirar la espera y contarlo): el scrypt
    # va en un hilo y, si no, las peticiones concurrentes pasarían todas con la cuenta a cero.
    limiter.failed(*keys)
    ok, wait = await asyncio.to_thread(_verify_current, caller, given, limiter)
    if wait > 0:
        raise _too_many(wait)
    if not ok:
        act = ACTIONS[action_id]
        await audit(
            actor, Decision("deny", "invalid_credential", act.level, act.id),
            resource_type="user", resource_id=caller.user.id, detail={"origin": origin_class(request)},
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid_current_password")
    limiter.succeeded(*keys)


@router.get("/me")
def me(
    actor: Actor = Depends(current_actor),
    caller: PersonalCaller = Depends(current_caller),
    _: Decision = gate("self.me.read"),
) -> dict[str, Any]:
    return _me(caller, actor)


@router.patch("/me")
def update_me(
    body: MeUpdate,
    actor: Actor = Depends(current_actor),
    caller: PersonalCaller = Depends(current_caller),
    decision: Decision = gate("self.me.update"),
) -> dict[str, Any]:
    """El dispositivo de avisos de la persona (#407): solo uno de sus aparatos personales activos;
    un aviso privado nunca suena en un aparato del hogar ni de otra persona."""
    patch = body.model_dump(exclude_unset=True)
    if "notify_client_id" in patch:
        notify = patch["notify_client_id"]
        home_id = caller.device.home_id
        with Session(get_engine()) as session:
            if notify is not None and not personal_device_ok(
                session, caller.user.id, home_id, notify
            ):
                raise HTTPException(status_code=422, detail=INVALID_NOTIFY_DEVICE)
            membership = session.get(MembershipRecord, (caller.user.id, home_id))
            if membership is None:  # dada de baja entre la auth y aquí
                raise HTTPException(status_code=401, detail="not_authenticated")
            membership.notify_client_id = notify
            session.add(membership)
            session.commit()
        # Lo que cambió, sin su valor: una elección, no un dato. Un cuerpo vacío no cambia nada.
        audit_sync(
            actor, decision, resource_type="user", resource_id=caller.user.id, outcome="ok",
            target="notify_device",
        )
    return _me(caller, actor)


def _set_own_password(caller: PersonalCaller, actor: Actor, decision: Decision, new: str) -> list[str]:
    """Los aparatos retirados: si era provisional (`at_login`), como al elegirla al entrar, fuera sus otros
    aparatos menos este (quien la puso pudo entrar antes); si no, ninguno."""
    password_hash = hash_password(new)  # antes de tomar la escritura: el scrypt tarda
    with Session(get_engine()) as session:
        write_lock(session)
        user = session.get(UserRecord, caller.user.id)
        if user is None:  # dada de baja entre la auth y aquí
            raise HTTPException(status_code=401, detail="not_authenticated")
        if user.password_hash != caller.user.password_hash:
            # Otro la cambió tras comprobarla (la máquina que la restablece): no se pisa la suya.
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="invalid_current_password"
            )
        provisional = user.must_change_password == "at_login"
        user.password_hash, user.must_change_password = password_hash, None
        session.add(user)
        add_audit(
            session, actor, decision, resource_type="user", resource_id=user.id, outcome="ok"
        )
        retired = _retire_others(session, user.id, keep=caller.device.id) if provisional else []
        session.commit()
        return retired


@router.put("/me/password", status_code=status.HTTP_204_NO_CONTENT)
async def set_my_password(
    body: OwnPasswordSet,
    request: Request,
    actor: Actor = Depends(current_actor),
    caller: PersonalCaller = Depends(current_caller),
    decision: Decision = gate("self.password.set"),
) -> None:
    """La suya, con la actual (también la provisional o una de antes de 5.40). Las sesiones abiertas
    siguen, salvo si era provisional: entonces solo sigue esta. Un aparato se retira aparte (`DELETE
    /auth/devices/{id}`)."""
    await _check_current_password(
        request, caller, actor, "self.password.set", body.current_password
    )
    if body.new_password == body.current_password:
        raise HTTPException(status_code=422, detail="password_unchanged")
    retired = await asyncio.to_thread(
        _set_own_password, caller, actor, decision, body.new_password
    )
    for device_id in retired:
        device_retired(request.app, device_id, personal=True)


@router.get("/devices")
def my_devices(
    caller: PersonalCaller = Depends(current_caller), _: Decision = gate("self.devices.list")
) -> list[dict[str, Any]]:
    with Session(get_engine()) as session:
        rows = session.exec(
            select(ClientRecord).where(
                ClientRecord.user_id == caller.user.id,
                ClientRecord.retired_at.is_(None),  # type: ignore[union-attr]
            )
        ).all()
    return [_device_view(r, caller.device.id) for r in rows]


def _retire_own(caller: PersonalCaller, device_id: str, *, logout: bool = False) -> bool | None:
    """Retira uno de los suyos: None si no lo hizo; si no, si se guarda su sitio (`keep`)."""
    with Session(get_engine()) as session:
        write_lock(session)
        rec = session.get(ClientRecord, device_id)
        if rec is None or rec.user_id != caller.user.id or rec.retired_at is not None:
            return None
        if device_id == caller.device.id and rec.key_hash != caller.device.key_hash:
            return None  # la misma instalación volvió a entrar entre medias: no se corta la sesión nueva
        # Desactivado por un admin mientras salía: no se guarda sitio (ni su instalación: `retire_client`).
        keep = logout and rec.installation_id is not None and rec.is_active
        retire_client(session, rec, keep=keep)
        return keep


@router.delete("/devices/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
async def retire_my_device(
    device_id: str,
    request: Request,
    body: CurrentPassword | None = None,
    actor: Actor = Depends(current_actor),
    caller: PersonalCaller = Depends(current_caller),
    decision: Decision = gate("self.devices.retire"),
) -> None:
    # Retirar el de esta petición es cerrar sesión; retirar otro aparato (quitarle el acceso) exige
    # la contraseña actual: con solo un token robado no se echa a su dueño.
    if device_id != caller.device.id:
        await _check_current_password(
            request, caller, actor, "self.devices.retire", body.current_password if body else None
        )
    if await asyncio.to_thread(_retire_own, caller, device_id) is None:
        raise HTTPException(status_code=404, detail="Device not found")  # ajeno o inexistente
    await audit(actor, decision, resource_type="device", resource_id=device_id, outcome="ok")
    device_retired(request.app, device_id, personal=True)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    actor: Actor = Depends(current_actor),
    caller: PersonalCaller = Depends(current_caller),
    decision: Decision = gate("self.logout"),
) -> None:
    # None: ya lo retiró otro, o volvió a entrar con otra clave; quien lo hizo cerró sus sesiones.
    keep = await asyncio.to_thread(_retire_own, caller, caller.device.id, logout=True)
    if keep is not None:
        device_retired(request.app, caller.device.id, personal=True, keep=keep)
    await audit(actor, decision, resource_type="device", resource_id=caller.device.id, outcome="ok")
