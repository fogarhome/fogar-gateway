"""/auth (M20): cada inicio de sesión es un dispositivo personal con su token."""

import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlmodel import Session, select
from starlette.testclient import TestClient

from fogar_gateway.db.models import AuditEventRecord, ClientRecord, MembershipRecord, UserRecord
from fogar_gateway.main import app
from fogar_gateway.services.attachments import LIMITS
from fogar_gateway.services.auth import hash_key, hash_password
from tests.integration.conftest import _configure_app_mocks

PASSWORD = "una frase bastante larga"


def _add_user(db_engine, username: str, role: str = "member", *, active: bool = True) -> str:
    with Session(db_engine) as s:
        user = UserRecord(
            username=username, display_name=username.title(),
            password_hash=hash_password(PASSWORD), is_active=active,
        )
        s.add(user)
        s.commit()
        s.add(MembershipRecord(user_id=user.id, home_id="home", role=role))
        s.commit()
        return user.id


@pytest.fixture
def users(db_engine):
    return {"sito": _add_user(db_engine, "sito", "owner"), "ana": _add_user(db_engine, "ana")}


def _http(mock_registry, monkeypatch, peer="127.0.0.1", **kw) -> TestClient:
    _configure_app_mocks(mock_registry, monkeypatch)
    return TestClient(app, client=(peer, 50000), **kw)


@pytest.fixture
def http(mock_services, mock_registry, monkeypatch, users):
    with _http(mock_registry, monkeypatch) as c:
        yield c


ALL_SCOPES = ["conversations:write", "home:admin"]


def _login(http, username="sito", password=PASSWORD, **extra):
    # Pide todo: lo concedido lo recorta el rol (#410).
    body = {"username": username, "password": password, "device_name": "Mac de Sito",
            "scopes": ALL_SCOPES, **extra}
    return http.post("/auth/login", json=body)


def _bearer(key: str) -> dict[str, str]:
    return {"authorization": f"Bearer {key}"}


def retire(http, device_id: str, token: str, password: str | None = PASSWORD):
    """`DELETE /auth/devices/{id}`: retirar otro aparato propio exige la contraseña actual."""
    return http.request(
        "DELETE", f"/auth/devices/{device_id}", headers=_bearer(token),
        **({"json": {"current_password": password}} if password is not None else {}),
    )


def test_login_creates_a_personal_device_and_returns_its_token_once(http, db_engine, users):
    r = _login(http, "SITO", client_type="app", capabilities=["screen", "mic"])
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["token"].startswith("fgr_")
    assert body["user"] == {"id": users["sito"], "username": "sito", "display_name": "Sito",
                            "role": "owner", "role_id": None}
    assert body["home"] == {"id": "home", "name": "Mi hogar"}
    with Session(db_engine) as s:
        device = s.get(ClientRecord, body["client_id"])
    assert device.user_id == users["sito"] and device.home_id == "home"
    assert device.key_hash == hash_key(body["token"])
    assert device.capabilities == '["screen", "mic"]' and device.client_type == "app"
    assert device.last_seen_at is not None


@pytest.mark.parametrize(
    ("username", "password"), [("sito", "mala"), ("nadie", PASSWORD), ("", PASSWORD)]
)
def test_bad_credentials_are_one_error(http, username, password, caplog):
    r = _login(http, username, password)
    assert r.status_code in (401, 422)
    if r.status_code == 401:
        assert r.json()["detail"] == "invalid_credentials"
    assert password not in caplog.text and (not username or username not in caplog.text)


def test_an_inactive_user_or_one_without_home_cannot_log_in(http, db_engine):
    _add_user(db_engine, "baja", active=False)
    with Session(db_engine) as s:
        s.add(UserRecord(username="suelto", display_name="S", password_hash=hash_password(PASSWORD)))
        s.commit()
    assert _login(http, "baja").status_code == 401
    assert _login(http, "suelto").status_code == 401


def test_repeated_failures_wait_then_a_success_resets(http):
    for _ in range(5):
        assert _login(http, password="mala").status_code == 401
    assert _login(http, password="mala").status_code == 401  # el 6.º cuenta y bloquea
    r = _login(http)  # ni con la buena mientras dura la espera
    assert r.status_code == 429 and r.json()["detail"] == "too_many_attempts"
    assert int(r.headers["retry-after"]) >= 1


def test_login_over_plain_http_from_the_lan_is_refused(mock_services, mock_registry, monkeypatch, users):
    with _http(mock_registry, monkeypatch, peer="192.168.1.30") as c:
        r = _login(c)
    assert r.status_code == 403 and r.json()["detail"] == "insecure_transport"
    with _http(mock_registry, monkeypatch, peer="100.100.1.2") as c:  # tailnet
        assert _login(c).status_code == 201


def test_me_and_devices_with_the_token(http, users):
    first = _login(http).json()
    second = _login(http, device_name="iPhone").json()
    _login(http, "ana")  # de otra persona: no sale
    r = http.get("/auth/me", headers=_bearer(second["token"]))
    assert r.status_code == 200
    assert r.json()["user"]["id"] == users["sito"]
    assert r.json()["device"]["id"] == second["client_id"] and r.json()["device"]["current"]
    devices = http.get("/auth/devices", headers=_bearer(first["token"])).json()
    assert {d["id"]: d["current"] for d in devices} == {
        first["client_id"]: True, second["client_id"]: False,
    }
    # la web elige entre los activos y marca los que no pueden sonar un aviso (#407)
    assert all(d["is_active"] and d["push_enabled"] for d in devices)
    assert all(d["output_mode"] is None for d in devices)  # el login no lo fija


@pytest.mark.parametrize(
    "headers",
    [{}, {"authorization": "Bearer nope"}, {"authorization": "Basic abc"},
     {"authorization": "Bearer "}],
)
def test_without_a_valid_token_is_401(http, headers):
    r = http.get("/auth/me", headers=headers)
    assert r.status_code == 401 and r.json()["detail"] == "not_authenticated"


def test_a_paired_home_device_has_no_account(http, admin_headers):
    key = http.post("/home/devices", json={"name": "Tele"}, headers=admin_headers).json()["client_key"]
    assert http.get("/auth/me", headers=_bearer(key)).status_code == 401


def test_a_deactivated_user_loses_every_device_at_once(http, db_engine, users):
    key = _login(http).json()["token"]
    with Session(db_engine) as s:
        user = s.get(UserRecord, users["sito"])
        user.is_active = False
        s.add(user)
        s.commit()
    assert http.get("/auth/me", headers=_bearer(key)).status_code == 401


def test_logout_retires_this_device_only(http, db_engine):
    a = _login(http).json()
    b = _login(http, device_name="iPhone").json()
    assert http.post("/auth/logout", headers=_bearer(a["token"])).status_code == 204
    assert http.get("/auth/me", headers=_bearer(a["token"])).status_code == 401
    assert http.get("/auth/me", headers=_bearer(b["token"])).status_code == 200
    with Session(db_engine) as s:
        retired = s.get(ClientRecord, a["client_id"])
    assert retired.retired_at is not None  # retirado, no borrado (sus conversaciones siguen)


def test_retiring_a_device_of_mine_but_never_someone_elses(http):
    mine = _login(http).json()
    other = _login(http, device_name="iPad").json()
    anas = _login(http, "ana").json()
    assert retire(http, anas["client_id"], mine["token"]).status_code == 404
    assert http.get("/auth/me", headers=_bearer(anas["token"])).status_code == 200
    assert retire(http, other["client_id"], mine["token"]).status_code == 204
    assert http.get("/auth/me", headers=_bearer(other["token"])).status_code == 401
    assert retire(http, other["client_id"], mine["token"]).status_code == 404


def test_retiring_closes_the_live_sessions_right_away(http, monkeypatch):
    """Sin esperar a la revalidación: las sesiones vivas del dispositivo reciben revoke()."""
    revoked: list[str] = []

    class FakeBridge:
        def __init__(self, cid: str) -> None:
            self.cid = cid

        def revoke(self) -> None:
            revoked.append(self.cid)

    device = _login(http).json()
    registry = app.state.client_registry
    monkeypatch.setattr(registry, "for_client", lambda cid: [FakeBridge(cid)], raising=False)
    http.post("/auth/logout", headers=_bearer(device["token"]))
    assert revoked == [device["client_id"]]


def test_the_web_fallback_does_not_swallow_auth(http):
    assert http.get("/auth/nada").status_code == 404
    assert http.get("/auth/nada").headers["content-type"].startswith("application/json")


def test_login_never_logs_the_token(http, caplog):
    key = _login(http).json()["token"]
    assert key not in caplog.text and PASSWORD not in caplog.text


def test_devices_query_lists_only_live_ones(http, db_engine):
    a = _login(http).json()
    _login(http, device_name="viejo")
    http.post("/auth/logout", headers=_bearer(_login(http, device_name="x").json()["token"]))
    names = {d["name"] for d in http.get("/auth/devices", headers=_bearer(a["token"])).json()}
    assert names == {"Mac de Sito", "viejo"}
    with Session(db_engine) as s:
        assert len(s.exec(select(ClientRecord)).all()) == 3  # el retirado sigue en la BD


# ── /admin por rol (paso 4) ─────────────────────────────────────────────────


@pytest.mark.parametrize(("path", "scope"), [
    ("/home/devices", "home:read"), ("/system/state", "home:read"), ("/home/pairing", "home:admin"),
])
def test_admin_is_for_owners_and_admins(http, db_engine, path, scope):
    _add_user(db_engine, "admi", "admin")
    owner = _bearer(_login(http).json()["token"])
    admin = _bearer(_login(http, "admi").json()["token"])
    member = _bearer(_login(http, "ana").json()["token"])
    assert http.get(path, headers=owner).status_code == 200
    assert http.get(path, headers=admin).status_code == 200
    r = http.get(path, headers=member)  # pidió home:admin, pero su rol no llega a home:read (#410)
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"
    assert f'scope="{scope}"' in r.headers["www-authenticate"]


def test_admin_refuses_a_paired_device_key_and_a_bad_admin_token(http, admin_headers):
    key = http.post("/home/devices", json={"name": "Tele"}, headers=admin_headers).json()["client_key"]
    # 5.0 (#410): la clave de un aparato del hogar autentica, pero nunca llega a home:admin.
    r = http.get("/home/devices", headers=_bearer(key))
    assert r.status_code == 403 and r.json()["detail"] == "missing_scope"
    owner = _bearer(_login(http).json()["token"])
    # Un X-Admin-Token presente manda: si no vale, 401 aunque el Bearer sí valga.
    assert http.get("/home/devices", headers={**owner, "x-admin-token": "mal"}).status_code == 401


def test_a_demoted_user_loses_admin_at_once(http, db_engine, users):
    owner = _bearer(_login(http).json()["token"])
    assert http.get("/home/devices", headers=owner).status_code == 200
    with Session(db_engine) as s:
        m = s.get(MembershipRecord, (users["sito"], "home"))
        m.role = "member"
        s.add(m)
        s.commit()
    assert http.get("/home/devices", headers=owner).status_code == 403


# ── /auth/* son acciones `self.*` (ADR §2.8, A6) ───────────────────────────────────────────


def _audit(db_engine, *actions: str) -> list[AuditEventRecord]:
    with Session(db_engine) as s:
        rows = s.exec(select(AuditEventRecord).order_by(AuditEventRecord.id)).all()
    return [r for r in rows if not actions or r.action in actions]


def test_me_says_which_levels_the_actor_may_use_so_the_panel_does_not_compute_admin(http):
    owner = _login(http).json()  # pidió home:admin y su rol lo concede
    ana = _login(http, "ana").json()  # pidió home:admin, pero su rol (member) no
    # El login ya los trae (la web decide con ellos antes de que conteste /auth/me).
    assert owner["levels"] == ["read", "operate", "sensitive", "manage"] and ana["levels"] == ["read", "operate"]
    assert http.get("/auth/me", headers=_bearer(owner["token"])).json()["levels"] == [
        "read", "operate", "sensitive", "manage"]
    me = http.get("/auth/me", headers=_bearer(ana["token"])).json()
    assert me["levels"] == ["read", "operate"] and "home:admin" not in me["scopes"]
    # El aparato manda: la dueña con un aparato sin `home:admin` tampoco llega a manage.
    weak = http.post(
        "/auth/login", json={"username": "sito", "password": PASSWORD, "device_name": "Solo chat",
                           "scopes": ["conversations:write"]},
    ).json()
    assert http.get("/auth/me", headers=_bearer(weak["token"])).json()["levels"] == ["read", "operate"]
    assert http.patch("/auth/me", json={}, headers=_bearer(owner["token"])).json()["levels"][-1] == "manage"


def test_retiring_another_device_of_mine_needs_the_current_password(http, db_engine):
    mine = _login(http).json()
    other = _login(http, device_name="iPad").json()
    gone = f"/auth/devices/{other['client_id']}"
    me = _bearer(mine["token"])
    r = http.delete(gone, headers=me)  # sin cuerpo
    assert r.status_code == 422 and r.json()["detail"] == "current_password_required"
    r = retire(http, other["client_id"], mine["token"], "otra frase distinta")
    assert r.status_code == 403 and r.json()["detail"] == "invalid_current_password"
    assert http.get("/auth/me", headers=_bearer(other["token"])).status_code == 200  # sigue vivo
    assert retire(http, other["client_id"], mine["token"]).status_code == 204
    assert http.get("/auth/me", headers=_bearer(other["token"])).status_code == 401
    # Cerrar esta sesión no pide nada: no es quitarle el acceso a otro aparato.
    assert http.delete(f"/auth/devices/{mine['client_id']}", headers=me).status_code == 204
    rows = _audit(db_engine, "self.devices.retire")
    # Solo lo que se ejecutó (los dos 204) y el intento con la contraseña mala; el 422 no deja fila.
    assert [(r.effect, r.reason, r.outcome) for r in rows] == [
        ("deny", "invalid_credential", None), ("allow", None, "ok"), ("allow", None, "ok")]
    # Una contraseña equivocada no se guarda, ni la buena.
    text = " ".join(str(v) for r in _audit(db_engine) for v in r.model_dump().values())
    assert "otra frase" not in text and PASSWORD not in text


def test_the_current_password_shares_the_login_limiter(http):
    mine = _login(http).json()
    other = _login(http, device_name="iPad").json()
    for _ in range(6):  # los 5 primeros fallos son gratis; el 6.º ya espera
        assert retire(http, other["client_id"], mine["token"], "mala y larga").status_code == 403
    r = retire(http, other["client_id"], mine["token"])  # ni con la buena mientras dura la espera
    assert r.status_code == 429 and r.json()["detail"] == "too_many_attempts"
    assert int(r.headers["retry-after"]) >= 1
    assert _login(http).status_code == 429  # mismas llaves: el login de esa persona también espera


def test_patch_me_does_not_change_the_password(http):
    me = _bearer(_login(http).json()["token"])
    r = http.patch("/auth/me", json={"password": "una frase nueva y larga", "current_password": PASSWORD}, headers=me)
    assert r.status_code == 422  # la contraseña tiene su ruta, `PUT /auth/me/password`
    assert _login(http, password=PASSWORD).status_code == 201
    assert http.patch("/auth/me", json={"notify_client_id": None}, headers=me).status_code == 200


def test_the_current_password_only_travels_over_a_secure_transport(
    mock_services, mock_registry, monkeypatch, users
):
    with _http(mock_registry, monkeypatch) as local:
        mine = _login(local).json()
        other = _login(local, device_name="iPad").json()
    with _http(mock_registry, monkeypatch, peer="192.168.1.30") as lan:  # el mismo token, desde la LAN
        r = retire(lan, other["client_id"], mine["token"])
        assert r.status_code == 403 and r.json()["detail"] == "insecure_transport"
        assert lan.get("/auth/me", headers=_bearer(other["token"])).status_code == 200  # sigue vivo
        # Cerrar esta sesión no lleva contraseña: sigue valiendo desde la LAN.
        assert lan.delete(f"/auth/devices/{mine['client_id']}", headers=_bearer(mine["token"])).status_code == 204


def test_concurrent_wrong_passwords_do_not_all_get_verified(http, monkeypatch):
    """El intento cuenta antes del scrypt: veinte peticiones a la vez no son veinte intentos gratis."""
    mine = _login(http).json()
    other = _login(http, device_name="iPad").json()
    verified = []

    def slow_wrong(given, stored):
        verified.append(given)
        time.sleep(0.05)  # el scrypt de verdad: tiempo para que las demás lleguen mientras
        return False

    monkeypatch.setattr("fogar_gateway.api.auth_routes.verify_password", slow_wrong)
    with ThreadPoolExecutor(20) as pool:
        codes = list(pool.map(
            lambda _: retire(http, other["client_id"], mine["token"], "mala y larga").status_code, range(20)
        ))
    assert len(verified) <= 6  # 5 gratis + el que ya espera, como el login en serie
    assert codes.count(403) == len(verified) and codes.count(429) == 20 - len(verified)


def test_self_actions_are_audited_and_reads_are_not(http, db_engine):
    mine = _login(http).json()
    me = _bearer(mine["token"])
    http.get("/auth/me", headers=me)
    http.get("/auth/devices", headers=me)
    assert [r.action for r in _audit(db_engine)] == ["auth.login"]  # las lecturas no dejan fila
    http.patch("/auth/me", json={"notify_client_id": None}, headers=me)
    http.post("/auth/logout", headers=me)
    rows = _audit(db_engine)
    assert [r.action for r in rows] == ["auth.login", "self.me.update", "self.logout"]
    login, update, _ = rows
    assert (login.effect, login.level, login.resource_type, login.resource_id) == (
        "allow", "manage", "device", mine["client_id"])
    assert json.loads(login.detail)["scopes_added"] == (  # lo concedido, con lo que `home:admin` implica
        "conversations:read,conversations:write,home:admin,home:control,home:read")
    assert (update.actor_kind, update.role, update.channel, update.device_id) == (
        "person", "owner", "http", mine["client_id"])
    assert update.user_id == mine["user"]["id"] and update.trace_id


def test_a_failed_login_leaves_a_deny_without_what_was_typed(http, db_engine):
    assert _login(http, "sito", "mala y larga").status_code == 401
    assert _login(http, "nadie", PASSWORD).status_code == 401
    rows = _audit(db_engine)
    assert [(r.action, r.effect, r.reason, r.actor_kind, r.user_id) for r in rows] == [
        ("auth.login", "deny", "invalid_credential", "unknown", None)] * 2
    text = " ".join(str(v) for r in rows for v in r.model_dump().values())
    assert "nadie" not in text and "mala y larga" not in text and PASSWORD not in text


def test_an_admin_token_cannot_use_auth_the_accounts_are_personal(http, admin_headers):
    for method, path in (
        ("get", "/auth/me"), ("get", "/auth/devices"), ("post", "/auth/logout"),
        ("put", "/auth/me/password"),
    ):
        r = getattr(http, method)(path, headers=admin_headers)
        assert r.status_code == 401 and r.json()["detail"] == "not_authenticated"


# --- Mi contraseña (`PUT /auth/me/password`) --------------------------------------------------

NEW = "otra frase nueva y larga"


def _change(http, token: str, current: str | None = PASSWORD, new: str = NEW):
    body = {"new_password": new, **({"current_password": current} if current is not None else {})}
    return http.put("/auth/me/password", json=body, headers=_bearer(token))


def test_changing_my_password_keeps_every_device_signed_in(http, db_engine, caplog):
    # Un miembro con lo mínimo: es suyo, no pide permiso sobre personas.
    mine = _login(http, "ana", scopes=["conversations:write"]).json()
    other = _login(http, "ana", device_name="iPad").json()
    r = _change(http, mine["token"])
    assert r.status_code == 204 and not r.content, r.text
    assert _login(http, "ana").status_code == 401  # la de antes ya no vale
    assert _login(http, "ana", NEW).status_code == 201
    assert _login(http, "sito").status_code == 201  # la de otra persona no cambia
    # Como el restablecimiento de un administrador: ningún aparato pierde la sesión.
    for token in (mine["token"], other["token"]):
        assert http.get("/auth/me", headers=_bearer(token)).status_code == 200
    [row] = _audit(db_engine, "self.password.set")
    assert (row.effect, row.outcome, row.resource_type, row.resource_id, row.device_id) == (
        "allow", "ok", "user", mine["user"]["id"], mine["client_id"])
    text = caplog.text + " ".join(str(v) for r in _audit(db_engine) for v in r.model_dump().values())
    assert NEW not in text and PASSWORD not in text


def test_changing_my_password_needs_the_current_one(http, db_engine):
    token = _login(http).json()["token"]
    r = _change(http, token, None)
    assert r.status_code == 422 and r.json()["detail"] == "current_password_required"
    r = _change(http, token, "mala y larga")
    assert r.status_code == 403 and r.json()["detail"] == "invalid_current_password"
    assert _login(http).status_code == 201  # sigue la de antes
    rows = _audit(db_engine, "self.password.set")
    assert [(r.effect, r.reason) for r in rows] == [("deny", "invalid_credential")]
    assert "mala y larga" not in str([r.model_dump() for r in rows])


def test_changing_my_password_shares_the_login_limiter(http):
    token = _login(http).json()["token"]
    for _ in range(6):
        assert _change(http, token, "mala y larga").status_code == 403
    r = _change(http, token)
    assert r.status_code == 429 and r.json()["detail"] == "too_many_attempts"
    assert int(r.headers["retry-after"]) >= 1
    assert _login(http).status_code == 429


def test_my_password_only_travels_over_a_secure_transport(
    mock_services, mock_registry, monkeypatch, users
):
    with _http(mock_registry, monkeypatch) as local:
        token = _login(local).json()["token"]
    with _http(mock_registry, monkeypatch, peer="192.168.1.30") as lan:
        r = _change(lan, token)
        assert r.status_code == 403 and r.json()["detail"] == "insecure_transport"
    with _http(mock_registry, monkeypatch) as local:
        assert _login(local).status_code == 201  # no cambió


def test_a_home_device_has_no_password_to_change(http, admin_headers):
    key = http.post("/home/devices", json={"name": "Tele"}, headers=admin_headers).json()["client_key"]
    r = _change(http, key)
    assert r.status_code == 401 and r.json()["detail"] == "not_authenticated"


@pytest.mark.parametrize("new", ["corta77", "larguisima" * 103])
def test_an_invalid_new_password_is_never_echoed(http, new, caplog):
    token = _login(http).json()["token"]
    r = _change(http, token, new=new)
    assert r.status_code == 422 and r.json()["detail"][0]["loc"] == ["body", "new_password"]
    assert new not in r.text and PASSWORD not in r.text
    assert new not in caplog.text and PASSWORD not in caplog.text
    assert _login(http).status_code == 201


def test_a_reset_by_an_admin_meanwhile_wins(http, db_engine, users, monkeypatch):
    """La actual se comprobó contra la de antes: quien la sabía no pisa la que acaba de poner un admin."""
    token = _login(http).json()["token"]
    reset = "la que puso un administrador"

    def reset_meanwhile(given, stored):
        with Session(db_engine) as s:
            user = s.get(UserRecord, users["sito"])
            user.password_hash = hash_password(reset)
            s.add(user)
            s.commit()
        return True

    with monkeypatch.context() as m:
        m.setattr("fogar_gateway.api.auth_routes.verify_password", reset_meanwhile)
        r = _change(http, token)
    assert r.status_code == 403 and r.json()["detail"] == "invalid_current_password"
    assert _login(http, password=reset).status_code == 201


def test_me_lists_what_this_gateway_supports(http):
    me = _bearer(_login(http).json()["token"])
    features = http.get("/auth/me", headers=me).json()["features"]
    assert {"attachments", "own_password", "reply_attachments"} <= set(features) and features == sorted(set(features))
    assert http.get("/auth/me", headers=me).json()["attachment_limits"] == LIMITS
    assert http.patch("/auth/me", json={}, headers=me).json()["features"] == features
