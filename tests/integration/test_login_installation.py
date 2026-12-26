"""`installation_id` en `POST /auth/login`: volver a entrar desde la misma instalación es el mismo
aparato, no otro más. No es una credencial y no se enseña ni se apunta en ningún sitio."""

import logging
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlmodel import Session, select

from fogar_gateway.db.models import (
    AuditEventRecord,
    ClientRecord,
    DisabledToolRecord,
    HomeRecord,
    MembershipRecord,
)
from fogar_gateway.main import app
from fogar_gateway.services import device_feed
from tests.integration.test_auth import (  # noqa: F401 — `http` y `users` son fixtures
    _add_user,
    _bearer,
    _login,
    http,
    retire,
    users,
)

INST = "a1B2-_" * 8  # 48 caracteres
OTHER = "f" * 32


def _enter(http, username="sito", installation_id=INST, **extra):  # noqa: F811
    r = _login(http, username, installation_id=installation_id, **extra)
    assert r.status_code == 201, r.text
    return r.json()


def _rows(db_engine) -> list[ClientRecord]:
    with Session(db_engine) as s:
        return list(s.exec(select(ClientRecord)).all())


def _logout(http, login) -> None:  # noqa: F811
    assert http.post("/auth/logout", headers=_bearer(login["token"])).status_code == 204


def _alive(http, login) -> bool:  # noqa: F811
    return http.get("/auth/me", headers=_bearer(login["token"])).status_code == 200


@pytest.fixture
def published(monkeypatch):
    """Los eventos de aparatos que salen por `/events`."""
    seen: list[dict] = []
    monkeypatch.setattr(device_feed, "publish", lambda _app, data, personal: seen.append(data))
    return seen


@pytest.mark.parametrize("logout", [True, False])
def test_logging_in_again_is_the_same_device_with_a_new_key(http, db_engine, monkeypatch, published, logout):  # noqa: F811
    revoked: list[str] = []

    class FakeBridge:
        def revoke(self) -> None:
            revoked.append("cut")

    first = _enter(http, capabilities=["screen"])
    created = _rows(db_engine)[0].created_at
    if logout:
        _logout(http, first)
    published.clear()
    monkeypatch.setattr(app.state.client_registry, "for_client", lambda cid: [FakeBridge()], raising=False)
    second = _enter(http, device_name="Otro nombre", capabilities=["mic"], scopes=["conversations:read"])

    assert second["client_id"] == first["client_id"] and second["token"] != first["token"]
    assert not _alive(http, first) and _alive(http, second)
    assert revoked == ["cut"]  # lo abierto con la clave de antes, sin esperar a la revalidación
    (row,) = _rows(db_engine)
    assert row.is_active and row.retired_at is None and row.created_at == created
    assert (row.name, row.capabilities) == ("Mac de Sito", '["mic"]')
    assert second["scopes"] == ["conversations:read"]  # lo que pide ahora, no lo de antes
    assert [e["type"] for e in published] == ["device_added" if logout else "device_updated"]
    with Session(db_engine) as s:
        logins = s.exec(select(AuditEventRecord).where(AuditEventRecord.action == "auth.login")).all()
    assert [r.resource_id for r in logins] == [first["client_id"]] * 2


def test_the_scopes_of_a_returning_device_are_capped_by_todays_role(http, db_engine, users):  # noqa: F811
    assert "home:admin" in _enter(http)["scopes"]
    with Session(db_engine) as s:
        m = s.get(MembershipRecord, (users["sito"], "home"))
        m.role = "member"
        s.add(m)
        s.commit()
    assert "home:admin" not in _enter(http)["scopes"]


def test_without_the_id_or_with_another_one_it_is_a_new_device(http, db_engine):  # noqa: F811
    ids = {_enter(http)["client_id"], _enter(http, installation_id=OTHER)["client_id"],
           _enter(http, installation_id=None)["client_id"], _login(http).json()["client_id"],
           _login(http).json()["client_id"]}
    assert len(ids) == 5 == len(_rows(db_engine))


def test_the_id_of_another_person_gives_nothing_of_theirs(http):  # noqa: F811
    sito = _enter(http)
    ana = _enter(http, "ana")
    assert ana["client_id"] != sito["client_id"] and ana["user"]["username"] == "ana"
    assert _alive(http, sito)  # su sesión sigue
    _logout(http, sito)
    assert _enter(http, "ana")["client_id"] == ana["client_id"]
    assert _enter(http)["client_id"] == sito["client_id"]


def test_the_id_is_not_a_credential(http, db_engine):  # noqa: F811
    first = _enter(http)
    before = _rows(db_engine)[0].model_dump()
    r = _login(http, password="mala y larga", installation_id=INST)
    assert r.status_code == 401 and r.json() == {"detail": "invalid_credentials"}
    # La misma respuesta con un id desconocido: no dice si existe.
    assert _login(http, password="mala y larga", installation_id=OTHER).json() == r.json()
    assert _rows(db_engine)[0].model_dump() == before and _alive(http, first)
    assert http.get("/auth/me", headers=_bearer(INST)).status_code == 401


@pytest.mark.parametrize("bad", ["", "a" * 31, "a" * 129, "a" * 31 + " ", "ñ" * 40, "a" * 40 + "\n", 7])
def test_a_malformed_id_is_422_and_never_echoed(http, db_engine, bad):  # noqa: F811
    r = _login(http, installation_id=bad)
    assert r.status_code == 422 and _rows(db_engine) == []
    assert "input" not in r.json()["detail"][0]


def test_the_id_never_leaves(http, db_engine, admin_headers, caplog, published):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    first = _enter(http)
    _logout(http, first)
    again = _enter(http)
    me = _bearer(again["token"])
    seen = [str(again), str(published), caplog.text]
    for path, headers in (
        ("/auth/me", me), ("/auth/devices", me), ("/home/devices", admin_headers),
        (f"/home/devices/{again['client_id']}", admin_headers), ("/home/audit", admin_headers),
    ):
        r = http.get(path, headers=headers)
        assert r.status_code == 200
        seen.append(r.text)
    with Session(db_engine) as s:
        seen += [str(r.model_dump()) for r in s.exec(select(AuditEventRecord)).all()]
    assert not [t for t in seen if INST in t or "installation_id" in t]


def test_what_an_admin_restricted_survives_leaving_and_coming_back(http, db_engine, admin_headers):  # noqa: F811
    first = _enter(http)
    device = f"/home/devices/{first['client_id']}"
    patch = {"name": "Mac del despacho", "allowed_agents": ["main"], "push_enabled": False}
    assert http.patch(device, json=patch, headers=admin_headers).status_code == 200
    assert http.put(f"{device}/tools/mac_open", json={"enabled": False}, headers=admin_headers).status_code == 204
    _logout(http, first)
    _enter(http)
    got = http.get(device, headers=admin_headers).json()
    assert {k: got[k] for k in patch} == patch
    with Session(db_engine) as s:
        assert s.get(DisabledToolRecord, (first["client_id"], "mac_open")) is not None
    # El espejo en memoria que decide las llamadas: tampoco se activa sola.
    assert "mac_open" in app.state.tool_catalog._disabled[first["client_id"]]


def test_a_device_an_admin_disabled_is_not_reactivated(http, db_engine, admin_headers):  # noqa: F811
    first = _enter(http)
    path = f"/home/devices/{first['client_id']}"
    assert http.patch(path, json={"is_active": False}, headers=admin_headers).status_code == 200
    second = _enter(http)  # como hoy: entra, con un aparato nuevo
    assert second["client_id"] != first["client_id"]
    assert http.get(path, headers=admin_headers).json()["is_active"] is False
    assert _enter(http)["client_id"] == second["client_id"]  # y desde ahí, siempre ese
    # Reactivarlo no le devuelve la instalación.
    assert http.patch(path, json={"is_active": True}, headers=admin_headers).status_code == 200
    assert _enter(http)["client_id"] == second["client_id"]


@pytest.mark.parametrize("how", ["admin", "mine", "this_one"])
def test_a_device_retired_from_a_list_comes_back_as_itself(http, db_engine, admin_headers, how):  # noqa: F811
    first = _enter(http)
    if how == "admin":
        r = http.delete(f"/home/devices/{first['client_id']}", headers=admin_headers)
    elif how == "mine":
        r = retire(http, first["client_id"], _login(http).json()["token"])
    else:
        r = retire(http, first["client_id"], first["token"], None)
    assert r.status_code == 204
    assert not _alive(http, first)
    second = _enter(http)
    assert second["client_id"] == first["client_id"] and _alive(http, second) and not _alive(http, first)


def test_a_disabled_device_stays_off_even_if_retired(http, db_engine, admin_headers):  # noqa: F811
    first = _enter(http)
    path = f"/home/devices/{first['client_id']}"
    assert http.patch(path, json={"is_active": False}, headers=admin_headers).status_code == 200
    assert http.delete(path, headers=admin_headers).status_code == 204
    assert _enter(http)["client_id"] != first["client_id"]


def test_a_name_taken_while_logged_out_is_not_repeated(http, db_engine):  # noqa: F811
    first = _enter(http, device_name="Mac")
    _logout(http, first)
    _enter(http, installation_id=OTHER, device_name="Mac")
    assert _enter(http)["client_id"] == first["client_id"]
    assert sorted(r.name for r in _rows(db_engine)) == ["Mac", "Mac 2"]


def test_two_installations_with_the_same_name_can_be_told_apart(http, db_engine):  # noqa: F811
    _enter(http, device_name="Mac")
    _enter(http, installation_id=OTHER, device_name="Mac")
    assert sorted(r.name for r in _rows(db_engine)) == ["Mac", "Mac 2"]


# ── el dispositivo de avisos ─────────────────────────────────────────────────────────────────


def _choose(http, login, device_id) -> None:  # noqa: F811
    r = http.patch("/auth/me", json={"notify_client_id": device_id}, headers=_bearer(login["token"]))
    assert r.status_code == 200 and r.json()["notify_client_id"] == device_id


def _shown(http, login):  # noqa: F811
    return http.get("/auth/me", headers=_bearer(login["token"])).json()["notify_client_id"]


def test_the_notify_device_waits_for_its_installation(http, admin_headers):  # noqa: F811
    mac, phone = _enter(http), _login(http, device_name="iPhone").json()
    _choose(http, mac, mac["client_id"])
    r = http.patch("/home", json={"notify_client_id": mac["client_id"]}, headers=admin_headers)
    assert r.status_code == 200
    _logout(http, mac)
    assert _shown(http, phone) is None  # retirado: ninguno
    assert http.get("/home", headers=admin_headers).json()["notify_client_id"] is None
    assert _shown(http, _enter(http)) == mac["client_id"]
    assert http.get("/home", headers=admin_headers).json()["notify_client_id"] == mac["client_id"]


@pytest.mark.parametrize("other", [True, False])
def test_a_later_choice_is_not_taken_back(http, other):  # noqa: F811
    mac, phone = _enter(http), _login(http, device_name="iPhone").json()
    _choose(http, mac, mac["client_id"])
    _logout(http, mac)
    chosen = phone["client_id"] if other else None
    _choose(http, phone, chosen)
    assert _shown(http, _enter(http)) == chosen


def test_retiring_it_from_the_list_loses_the_choice(http, db_engine, users, admin_headers):  # noqa: F811
    mac = _enter(http)
    _choose(http, mac, mac["client_id"])
    assert http.delete(f"/home/devices/{mac['client_id']}", headers=admin_headers).status_code == 204
    assert _shown(http, _enter(http)) is None
    with Session(db_engine) as s:
        assert s.get(MembershipRecord, (users["sito"], "home")).notify_client_id is None
        assert s.get(HomeRecord, "home").notify_client_id is None


# ── carreras ─────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("before", ["nothing", "active", "logged_out", "disabled"])
def test_simultaneous_logins_share_one_device(http, db_engine, admin_headers, before):  # noqa: F811
    if before != "nothing":
        first = _enter(http)
        if before == "logged_out":
            _logout(http, first)
        elif before == "disabled":
            http.patch(f"/home/devices/{first['client_id']}", json={"is_active": False}, headers=admin_headers)
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda _: _login(http, installation_id=INST), range(8)))
    assert [r.status_code for r in got] == [201] * 8
    assert len({r.json()["client_id"] for r in got}) == 1
    assert len([r for r in _rows(db_engine) if r.installation_id == INST]) == 1
    assert len(_rows(db_engine)) == (2 if before == "disabled" else 1)
    assert sum(_alive(http, r.json()) for r in got) == 1  # solo la última clave


def test_disabling_a_device_that_is_logging_out_is_never_lost(http, db_engine, admin_headers, monkeypatch):  # noqa: F811
    """El admin desactiva mientras el aparato cierra sesión: o queda desactivado, o se le dice 404."""
    from fogar_gateway.api import home_routes

    first = _enter(http)
    path = f"/home/devices/{first['client_id']}"
    real = home_routes.write_lock

    def after_logout(session):
        _logout(http, first)  # entre la lectura del admin y su escritura
        real(session)

    with monkeypatch.context() as m:
        m.setattr(home_routes, "write_lock", after_logout)
        assert http.patch(path, json={"is_active": False}, headers=admin_headers).status_code == 404
    assert http.patch(path, json={"is_active": False}, headers=admin_headers).status_code == 404
    # Al revés: desactivado antes de que el logout llegue a la BD, no guarda sitio.
    back = _enter(http)
    assert back["client_id"] == first["client_id"]
    assert http.patch(path, json={"is_active": False}, headers=admin_headers).status_code == 200
    assert http.post("/auth/logout", headers=_bearer(back["token"])).status_code == 401
    assert _enter(http)["client_id"] != first["client_id"]
    with Session(db_engine) as s:
        assert s.get(ClientRecord, first["client_id"]).is_active is False


def test_a_denied_change_does_not_wait_for_its_own_lock(http, db_engine):  # noqa: F811
    _add_user(db_engine, "admi", "admin")
    owner, admin = _enter(http), _enter(http, "admi")
    r = http.patch(f"/home/devices/{owner['client_id']}", json={"is_active": False}, headers=_bearer(admin["token"]))
    assert r.status_code == 403
    with Session(db_engine) as s:
        rows = s.exec(select(AuditEventRecord).where(AuditEventRecord.action == "home.devices.update")).all()
    assert [r.effect for r in rows] == ["deny"]


def test_a_late_logout_does_not_kill_the_session_that_came_back(http, monkeypatch):  # noqa: F811
    """El cierre de sesión se autenticó con la clave vieja y llega a la BD después del login nuevo."""
    from fogar_gateway.api import auth_routes

    first = _enter(http)
    again: list[dict] = []
    real = auth_routes._retire_own

    def late(*args, **kw):
        again.append(_enter(http))
        return real(*args, **kw)

    monkeypatch.setattr(auth_routes, "_retire_own", late)
    cut: list[str] = []
    monkeypatch.setattr(auth_routes, "device_retired", lambda *a, **kw: cut.append("retired"))
    _logout(http, first)
    assert _alive(http, again[0]) and cut == []
