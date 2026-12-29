"""Cada persona elige su contraseña. La que pone otra (al dar de alta, o la máquina al recuperarla) es
provisional: sirve para entrar una vez y elegir la suya en ese mismo inicio de sesión. Las de antes de
esta versión que ya se usaban se cambian desde una sesión abierta de la persona o con la CLI: quien
las conozca no puede adelantarse.

Datos falsos: Sito (dueño), Ana (miembro), Admi (admin); Nuria, a quien Admi da de alta."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlmodel import Session, select

from fogar_gateway.api import auth_routes
from fogar_gateway.db.models import ClientRecord, UserRecord
from fogar_gateway.services.tools import store as tools_store
from tests.integration.test_approval_routes import _conversation
from tests.integration.test_auth import PASSWORD
from tests.integration.test_person_agents import world  # noqa: F401
from tests.integration.test_roles import w  # noqa: F401

HTTPS = {"x-forwarded-proto": "https"}
CHAT = ["conversations:read", "conversations:write"]
GIVEN = "contrasena puesta por admi"
MINE = "la de nuria, solo suya"


def _login(client, username, password, new_password=None, name="aparato"):
    body = {"username": username, "password": password, "device_name": name, "scopes": CHAT}
    if new_password is not None:
        body["new_password"] = new_password
    return client.post("/auth/login", json=body, headers=HTTPS)


def _bearer(r) -> dict[str, str]:
    return {"authorization": f"Bearer {r.json()['token']}"}


def _change(client, headers, current, new):
    return client.put("/auth/me/password", json={"current_password": current, "new_password": new},
                       headers={**headers, **HTTPS})


def _state(db_engine, user_id):
    with Session(db_engine) as s:
        return s.get(UserRecord, user_id).must_change_password


def _add_nuria(client, w):  # noqa: F811
    r = client.post("/home/users", headers=w.admi, json={
        "username": "nuria", "display_name": "Nuria", "password": GIVEN, "allowed_agents": None})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_once_she_chooses_hers_the_provisional_one_no_longer_enters(client, w, db_engine):  # noqa: F811
    """La provisional del alta no da sesión por sí sola; elegida la suya, ya no sirve para nada. (Si quien
    la dio de alta se adelanta, ver test_choosing_after_a_reset_closes_whoever_got_in_before.)"""
    nuria = _add_nuria(client, w)
    assert _state(db_engine, nuria) == "at_login"
    first = _login(client, "nuria", GIVEN)
    assert (first.status_code, first.json()["detail"]) == (403, "password_change_required"), first.text
    suya = _login(client, "nuria", GIVEN, MINE, "móvil de Nuria")
    assert suya.status_code == 201, suya.text
    assert _state(db_engine, nuria) is None
    _conversation(db_engine, client, "de-nuria", suya.json()["client_id"], nuria)
    assert client.get("/conversations/de-nuria", headers=_bearer(suya)).status_code == 200
    for tried in (_login(client, "nuria", GIVEN), _login(client, "nuria", GIVEN, "otra mas larga aun")):
        assert tried.status_code == 401, tried.text
    assert _login(client, "nuria", MINE).status_code == 201


def test_a_wrong_password_says_nothing_about_a_provisional_one(client, w):  # noqa: F811
    _add_nuria(client, w)
    for r in (_login(client, "nuria", "no es esta para nada"), _login(client, "nuria", "nada", MINE)):
        assert (r.status_code, r.json()["detail"]) == (401, "invalid_credentials"), r.text


def test_the_new_one_must_be_new(client, w):  # noqa: F811
    _add_nuria(client, w)
    r = _login(client, "nuria", GIVEN, GIVEN)
    assert (r.status_code, r.json()["detail"]) == (422, "password_unchanged"), r.text
    assert _login(client, "nuria", GIVEN, "corta").status_code == 422


def test_two_first_logins_at_once_only_one_chooses(client, w, db_engine):  # noqa: F811
    _add_nuria(client, w)
    start = threading.Barrier(2)

    def go(new):
        start.wait()
        return _login(client, "nuria", GIVEN, new).status_code

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(go, ["primera frase larga", "segunda frase larga"]))
    assert codes == [201, 401], codes
    ok = [p for p in ("primera frase larga", "segunda frase larga") if _login(client, "nuria", p).status_code == 201]
    assert len(ok) == 1, ok


def test_choosing_after_a_reset_closes_whoever_got_in_before(client, w, db_engine):  # noqa: F811
    """Quien conocía la provisional y entró antes que la persona: la máquina pone otra, la persona elige
    la suya, y el aparato de quien se adelantó deja de valer."""
    nuria = _add_nuria(client, w)
    before = _login(client, "nuria", GIVEN, "elegida por admi larga", "de Admi")
    assert before.status_code == 201
    r = client.put(f"/home/users/{nuria}/password", json={"password": "provisional de la cli"}, headers=w.machine)
    assert r.status_code == 204, r.text
    assert _state(db_engine, nuria) == "at_login"
    assert client.get("/auth/me", headers=_bearer(before)).status_code == 200  # hasta que ella elija
    suya = _login(client, "nuria", "provisional de la cli", MINE, "móvil de Nuria")
    assert suya.status_code == 201, suya.text
    assert client.get("/auth/me", headers=_bearer(before)).status_code == 401
    assert client.get("/auth/me", headers=_bearer(suya)).status_code == 200


def _two_early_and_hers(client, w, nuria):  # noqa: F811
    """Quien conocía la provisional entró antes con dos aparatos; Nuria, con la que eligió ese otro;
    la máquina le pone una provisional nueva."""
    chosen = "elegida por admi larga"
    early = _login(client, "nuria", GIVEN, chosen, "de Admi")
    early2 = _login(client, "nuria", chosen, None, "otro de Admi")
    hers = _login(client, "nuria", chosen, None, "móvil de Nuria")
    assert [r.status_code for r in (early, early2, hers)] == [201, 201, 201]
    r = client.put(f"/home/users/{nuria}/password", json={"password": "provisional de la cli"}, headers=w.machine)
    assert r.status_code == 204, r.text
    return early, early2, hers


def test_choosing_from_her_session_after_a_reset_also_closes_whoever_got_in(client, w, db_engine, monkeypatch):  # noqa: F811
    """Lo mismo si la persona, con una sesión suya, cambia la provisional de la máquina en «Mis
    dispositivos»: quitar la marca `at_login` por cualquier camino retira sus otros aparatos y corta
    sus sesiones vivas."""
    cut: list[str] = []
    real = auth_routes.device_retired
    monkeypatch.setattr(auth_routes, "device_retired",
                        lambda app, cid, **kw: (cut.append(cid), real(app, cid, **kw))[1])
    nuria = _add_nuria(client, w)
    early, early2, hers = _two_early_and_hers(client, w, nuria)
    cut.clear()
    assert _change(client, _bearer(hers), "provisional de la cli", MINE).status_code == 204
    assert _state(db_engine, nuria) is None
    assert sorted(cut) == sorted([early.json()["client_id"], early2.json()["client_id"]])
    for r in (early, early2):
        assert client.get("/auth/me", headers=_bearer(r)).status_code == 401
    assert client.get("/auth/me", headers=_bearer(hers)).status_code == 200


def test_retiring_her_other_devices_is_all_or_nothing(client, w, db_engine, monkeypatch):  # noqa: F811
    """Si falla el retiro del segundo aparato, ni la contraseña ni el primero cambian."""
    nuria = _add_nuria(client, w)
    early, _, hers = _two_early_and_hers(client, w, nuria)
    real, calls = tools_store.forget_device, []

    def flaky(session, client_id):
        calls.append(client_id)
        if len(calls) == 2:
            raise RuntimeError("fallo simulado")
        return real(session, client_id)

    monkeypatch.setattr(tools_store, "forget_device", flaky)
    with pytest.raises(RuntimeError):
        _change(client, _bearer(hers), "provisional de la cli", MINE)
    monkeypatch.setattr(tools_store, "forget_device", real)
    assert _state(db_engine, nuria) == "at_login"
    with Session(db_engine) as s:
        alive = [r for r in s.exec(select(ClientRecord).where(ClientRecord.user_id == nuria)) if r.retired_at is None]
    assert len(alive) == 3
    assert client.get("/auth/me", headers=_bearer(early)).status_code == 200


def test_changing_a_password_that_was_hers_keeps_her_devices(client, w, db_engine):  # noqa: F811
    """Sin marca, o con `from_device` (una de antes), cambiarla no retira nada: sus sesiones siguen."""
    other = _login(client, "ana", PASSWORD, None, "tablet de Ana")
    assert other.status_code == 201
    assert _change(client, w.ana, PASSWORD, "una frase nueva larga").status_code == 204
    assert client.get("/auth/me", headers=_bearer(other)).status_code == 200
    _legacy(db_engine, w.ids["ana"])
    assert _change(client, w.ana, "una frase nueva larga", MINE).status_code == 204
    assert client.get("/auth/me", headers=_bearer(other)).status_code == 200


def test_each_person_changes_hers_with_the_current_one(client, w, db_engine):  # noqa: F811
    """Un miembro, que antes no podía, y una admin."""
    for who in ("ana", "admi"):
        r = _change(client, w[who], "no es la actual", "una frase nueva larga")
        assert (r.status_code, r.json()["detail"]) == (403, "invalid_current_password"), r.text
        r = _change(client, w[who], PASSWORD, PASSWORD)
        assert (r.status_code, r.json()["detail"]) == (422, "password_unchanged"), r.text
        assert _change(client, w[who], PASSWORD, "una frase nueva larga").status_code == 204
        assert _login(client, who, PASSWORD).status_code == 401
        assert _login(client, who, "una frase nueva larga").status_code == 201
        assert client.get("/auth/me", headers=w[who]).status_code == 200  # su sesión sigue
        assert _state(db_engine, w.ids[who]) is None


def test_changing_it_needs_a_secure_transport(client, w):  # noqa: F811
    r = client.put("/auth/me/password", json={"current_password": PASSWORD, "new_password": "una frase nueva"},
                    headers=w.ana)
    assert (r.status_code, r.json()["detail"]) == (403, "insecure_transport"), r.text


def test_a_household_device_has_no_password_to_change(client, w):  # noqa: F811
    r = _change(client, w.salon, PASSWORD, "una frase nueva larga")
    assert r.status_code in (401, 403), r.text


def _legacy(db_engine, user_id):
    with Session(db_engine) as s:
        user = s.get(UserRecord, user_id)
        user.must_change_password = "from_device"
        s.add(user)
        s.commit()


def test_an_old_password_of_a_used_account_is_changed_only_from_her_session(client, w, db_engine):  # noqa: F811
    """Tras actualizar: quien conocía la contraseña de Ana no entra ni la cambia; Ana, desde su móvil, sí."""
    _legacy(db_engine, w.ids["ana"])
    for r in (_login(client, "ana", PASSWORD), _login(client, "ana", PASSWORD, "elegida por otro larga")):
        assert (r.status_code, r.json()["detail"]) == (403, "password_change_on_device"), r.text
    assert client.get("/auth/me", headers=w.ana).status_code == 200  # su sesión sigue
    assert _change(client, w.ana, PASSWORD, MINE).status_code == 204
    assert _state(db_engine, w.ids["ana"]) is None
    assert _login(client, "ana", MINE).status_code == 201


def test_the_machine_unblocks_an_old_account(client, w, db_engine):  # noqa: F811
    _legacy(db_engine, w.ids["ana"])
    r = client.put(f"/home/users/{w.ids['ana']}/password", json={"password": "provisional de la cli"},
                   headers=w.machine)
    assert r.status_code == 204
    assert _login(client, "ana", "provisional de la cli", MINE).status_code == 201


@pytest.mark.parametrize("who", ["sito", "admi"])
def test_not_even_her_own_without_the_current_one(client, w, who):  # noqa: F811
    """Con un token suyo robado no se le cambia la contraseña: la propia, con la actual (`PUT /auth/me/password`)."""
    r = client.put(f"/home/users/{w.ids[who]}/password", json={"password": MINE}, headers=getattr(w, who))
    assert (r.status_code, r.json()["detail"]) == (403, "others_credential"), r.text
    assert _login(client, who, MINE).status_code == 401


def test_old_clients_log_in_as_before(client, w):  # noqa: F811
    """Una cuenta con su contraseña y un cliente que no conoce `new_password`: nada cambia."""
    r = _login(client, "ana", PASSWORD)
    assert r.status_code == 201 and r.json()["token"], r.text


def test_the_list_says_who_still_has_to_choose(client, w):  # noqa: F811
    _add_nuria(client, w)
    people = {u["username"]: u["must_change_password"] for u in client.get("/home/users", headers=w.sito).json()}
    assert (people["nuria"], people["ana"]) == ("at_login", None)


@pytest.mark.parametrize("who", ["sito", "admi"])
def test_nobody_sets_it_for_her_from_the_panel(client, w, who):  # noqa: F811
    r = client.put(f"/home/users/{w.ids['ana']}/password", json={"password": GIVEN}, headers=w[who])
    assert r.status_code == 403, r.text
