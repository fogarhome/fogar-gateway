"""
notify_device.py
~~~~~~~~~~~~~~~~
El dispositivo de avisos (5.0, #407): dónde suena un aviso. Uno del hogar (`homes`) y uno por
persona (`memberships`), FK a `clients` con ON DELETE SET NULL.

Reglas (las comprueba el gateway, no solo la web):
- El del hogar: cualquier aparato activo de ese hogar, del hogar o personal (un aviso común puede
  sonar en el móvil de alguien).
- El de una persona: solo uno de sus aparatos personales activos. Un aviso privado nunca llega a
  un aparato del hogar ni a uno de otra persona.
- «Activo»: no retirado y `is_active`; si es personal, de una persona activa.

Retirar un aparato (o borrarlo con su persona) lo quita de donde estuviera elegido
(`clear_notify_device`), salvo si es él mismo quien cierra sesión y su instalación puede volver
(`installation_id`): la elección espera y, mientras, se enseña como ninguna (`shown_choice`) y no
suena. Desactivarlo (`is_active` a falso, o desactivar a su persona) no lo
quita: la elección vuelve a valer al reactivarlo, y quien reparta los avisos ignora un aparato
inactivo.
"""

from sqlmodel import Session, col, update

from fogar_gateway.db.models import ClientRecord, HomeRecord, MembershipRecord, UserRecord

# El `detail` del 422 cuando el aparato elegido no vale (desconocido, retirado, inactivo, de otro
# hogar o, para una persona, que no es suyo).
INVALID_NOTIFY_DEVICE = "invalid_notify_device"


def _active(session: Session, rec: ClientRecord | None, home_id: str) -> ClientRecord | None:
    if rec is None or rec.home_id != home_id or rec.retired_at is not None or not rec.is_active:
        return None
    if rec.user_id is not None:
        user = session.get(UserRecord, rec.user_id)
        if user is None or not user.is_active:
            return None
    return rec


def home_device_ok(session: Session, home_id: str, client_id: str) -> bool:
    """`client_id` puede ser el dispositivo de avisos del hogar `home_id`."""
    return _active(session, session.get(ClientRecord, client_id), home_id) is not None


def personal_device_ok(session: Session, user_id: str, home_id: str, client_id: str) -> bool:
    """`client_id` puede ser el dispositivo de avisos de `user_id` en `home_id`: uno suyo."""
    rec = _active(session, session.get(ClientRecord, client_id), home_id)
    return rec is not None and rec.user_id == user_id


def clear_notify_device(session: Session, client_id: str) -> None:
    """Quita `client_id` de donde esté elegido (el hogar y las personas). Sin `commit`: va en la
    misma transacción que lo retira o lo borra."""
    for table in (HomeRecord, MembershipRecord):
        session.exec(  # type: ignore[call-overload]
            update(table)
            .where(col(table.notify_client_id) == client_id)
            .values(notify_client_id=None)
        )


def shown_choice(session: Session, client_id: str | None) -> str | None:
    """El dispositivo de avisos elegido como lo enseña la API: ninguno mientras esté retirado."""
    rec = session.get(ClientRecord, client_id) if client_id is not None else None
    return rec.id if rec is not None and rec.retired_at is None else None


def notify_client_for(session: Session, home_id: str, owner_user_id: str | None) -> str | None:
    """El dispositivo de avisos de una conversación (5.0 PR 2c.3), o None si no hay uno que
    valga ahora: el de su dueña si es privada (`owner_user_id`), el del hogar si es común. Se
    comprueba al repartir cada aviso, no solo al elegirlo: un aparato desactivado, retirado, de
    otro hogar, de una persona inactiva o (privada) que no es de su dueña no cuenta."""
    if owner_user_id is None:
        home = session.get(HomeRecord, home_id)
        chosen = home.notify_client_id if home is not None else None
        if chosen is None:
            return None
        return chosen if home_device_ok(session, home_id, chosen) else None
    membership = session.get(MembershipRecord, (owner_user_id, home_id))
    chosen = membership.notify_client_id if membership is not None else None
    if chosen is None:
        return None
    return chosen if personal_device_ok(session, owner_user_id, home_id, chosen) else None
