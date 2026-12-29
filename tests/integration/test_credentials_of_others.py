"""Nadie fija ni recibe la credencial de otra persona (su contraseña o la llave de su aparato) por la
API, tampoco el dueño ni un rol propio: solo la máquina (`X-Admin-Token`, la CLI). Con ella se
entraría como esa persona y se leería lo suyo (`invariants.md`).

Datos falsos: Sito (dueño), Ana (miembro), Admi y Otra (admins), Joan (miembro con un rol propio).
El `client` de los tests parece un proxy en la máquina: el login va con `X-Forwarded-Proto: https`
o como `tailscale serve`, los transportes que `login_transport_ok` deja pasar."""

from unittest.mock import AsyncMock

import pytest
from sqlmodel import Session

from fogar_gateway.db.models import UserRecord
from fogar_gateway.services.auth import verify_password
from tests.integration.test_approval_routes import _conversation, _device
from tests.integration.test_auth import _add_user

CHAT = ["conversations:read", "conversations:write"]
ADMIN = [*CHAT, "home:read", "home:admin"]
NEW = "una frase nueva bastante larga"
TRANSPORTS = {
    "tailscale-serve": {"tailscale-user-login": "alguien@example.com"},
    "proxy-https": {"x-forwarded-proto": "https"},
}


class House(dict):
    __getattr__ = dict.__getitem__


@pytest.fixture
def house(client, db_engine, mock_orchestrator):
    ids = {n: _add_user(db_engine, n, r) for n, r in
           (("sito", "owner"), ("ana", "member"), ("admi", "admin"), ("otra", "admin"), ("joan", "member"))}
    h = House(ids=ids)
    h["sito"] = _device(db_engine, "movil-sito", ADMIN, ids["sito"])
    h["ana"] = _device(db_engine, "movil-ana", CHAT, ids["ana"])
    h["admi"] = _device(db_engine, "movil-admi", ADMIN, ids["admi"])
    h["otra"] = _device(db_engine, "movil-otra", ADMIN, ids["otra"])
    h["joan"] = _device(db_engine, "movil-joan", [*ADMIN, "home:control"], ids["joan"])
    _device(db_engine, "salon", CHAT, None)  # un aparato del hogar
    _conversation(db_engine, client, "privada-ana", "movil-ana", ids["ana"])
    _conversation(db_engine, client, "privada-otra", "movil-otra", ids["otra"])
    mock_orchestrator.request = AsyncMock(return_value={"messages": [], "groups": [], "sessions": []})
    return h


VICTIMS = {  # usuario, su móvil, su conversación privada
    "ana": ("ana", "movil-ana", "privada-ana"),
    "otra": ("otra", "movil-otra", "privada-otra"),
}
ATTACKERS = ["admi", "sito"]  # una admin y el dueño


def _as(client, key: str, private: str) -> tuple[str | None, int]:
    """Con esa credencial: de quién es la cuenta (/auth/me) y qué da abrir la conversación privada."""
    h = {"authorization": f"Bearer {key}"}
    me = client.get("/auth/me", headers=h)
    who = me.json()["user"]["id"] if me.status_code == 200 else None
    return who, client.get(f"/conversations/{private}", headers=h).status_code


def _custom_role(client, house, *permissions) -> None:
    r = client.post("/home/roles", json={"name": "Propio", "permissions": list(permissions)}, headers=house.sito)
    assert r.status_code == 201, r.text
    r = client.patch(f"/home/users/{house.ids['joan']}", json={"role_id": r.json()["id"]}, headers=house.sito)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("attacker", ATTACKERS)
@pytest.mark.parametrize("victim", list(VICTIMS))
def test_nobody_gets_the_key_of_someone_elses_device(client, house, victim, attacker):
    _, device, private = VICTIMS[victim]
    assert client.get(f"/conversations/{private}", headers=house[attacker]).status_code in (403, 404)
    r = client.post(f"/home/devices/{device}/rotate-key", headers=house[attacker])
    who, conv = _as(client, r.json()["client_key"], private) if r.status_code == 200 else (None, None)
    assert (r.status_code, r.json().get("detail"), who) == (403, "others_credential", None), (who, conv)
    assert client.get("/auth/me", headers=house[victim]).status_code == 200  # su llave de antes sigue


def test_a_devices_role_does_not_get_the_key_of_a_members_device(client, house):
    _custom_role(client, house, "house.view", "house.control", "chat", "devices")
    r = client.post("/home/devices/movil-ana/rotate-key", headers=house.joan)
    assert (r.status_code, r.json().get("detail")) == (403, "others_credential"), r.text


@pytest.mark.parametrize("transport", list(TRANSPORTS))
@pytest.mark.parametrize("attacker", ATTACKERS)
@pytest.mark.parametrize("victim", list(VICTIMS))
def test_nobody_sets_someone_elses_password(client, house, db_engine, victim, attacker, transport):
    user, _, private = VICTIMS[victim]
    uid = house.ids[user]
    r = client.put(f"/home/users/{uid}/password", json={"password": NEW}, headers=house[attacker])
    with Session(db_engine) as s:
        changed = verify_password(NEW, s.get(UserRecord, uid).password_hash)
    login = client.post("/auth/login", headers=TRANSPORTS[transport],
                        json={"username": user, "password": NEW, "device_name": "otro"})
    assert (r.status_code, r.json().get("detail"), changed, login.status_code) == (
        403, "others_credential", False, 401), login.text


def test_a_people_role_does_not_set_a_members_password(client, house, db_engine):
    _custom_role(client, house, "house.view", "house.control", "chat", "people")
    r = client.put(f"/home/users/{house.ids['ana']}/password", json={"password": NEW}, headers=house.joan)
    assert (r.status_code, r.json().get("detail")) == (403, "others_credential"), r.text


def test_the_machine_still_recovers_a_password(client, house, admin_headers):
    """La recuperación de la CLI (`fogar-gw users reset-password`) sigue."""
    r = client.put(f"/home/users/{house.ids['ana']}/password", json={"password": NEW}, headers=admin_headers)
    assert r.status_code == 204, r.text


def test_the_machine_still_rotates_a_personal_key(client, house, admin_headers):
    r = client.post("/home/devices/movil-ana/rotate-key", headers=admin_headers)
    assert r.status_code == 200, r.text


def test_an_admin_still_rotates_a_household_device_and_her_own(client, house):
    assert client.post("/home/devices/salon/rotate-key", headers=house.admi).status_code == 200
    r = client.post("/home/devices/movil-admi/rotate-key", headers=house.admi)
    assert r.status_code == 200, r.text


def test_retiring_and_disabling_someone_elses_device_still_work(client, house):
    """Quien pierde el móvil sigue pudiendo pedir que se lo quiten."""
    r = client.patch("/home/devices/movil-ana", json={"is_active": False}, headers=house.admi)
    assert r.status_code == 200, r.text
    assert client.delete("/home/devices/movil-ana", headers=house.admi).status_code == 204


def test_a_refused_attempt_is_audited(client, house, admin_headers):
    client.post("/home/devices/movil-ana/rotate-key", headers=house.admi)
    events = client.get("/home/audit", headers=admin_headers).json()["events"]
    assert any((e["action"], e["effect"], e["reason"], e["resource_id"]) == (
        "home.devices.rotate_key", "deny", "others_credential", "movil-ana") for e in events), events
