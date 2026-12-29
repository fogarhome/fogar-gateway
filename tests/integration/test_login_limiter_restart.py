"""El freno de intentos de una cuenta que existe sobrevive a un reinicio del gateway: quien puede
reiniciarlo no recupera así los intentos contra la contraseña de otra persona."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from sqlmodel import Session, select
from starlette.testclient import TestClient

from fogar_gateway.api import auth_routes
from fogar_gateway.db.models import UserRecord
from fogar_gateway.main import app
from tests.integration.conftest import ADMIN_TOKEN, _configure_app_mocks
from tests.integration.test_auth import PASSWORD, _add_user


def _guess(c: TestClient, password: str, username: str = "victima"):
    return c.post("/auth/login", json={"username": username, "password": password, "device_name": "Prueba"})


def test_a_restart_keeps_the_brake_on_an_account(mock_services, mock_registry, monkeypatch, db_engine):
    _add_user(db_engine, "victima", "member")
    _configure_app_mocks(mock_registry, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        codes = [_guess(c, f"mala-{i}").status_code for i in range(7)]
    assert codes[:6] == [401] * 6 and codes[6] == 429, codes
    with TestClient(app, client=("127.0.0.2", 50000)) as c:  # otro arranque, y otra IP
        # Sin el freno guardado, aquí habría otros 5 intentos libres. Con él: 429 ya o, si la espera de
        # 1 s pasó mientras arrancaba, el siguiente fallo cuenta como el 7.º y vuelve a frenar.
        after = [_guess(c, f"mala-tras-reinicio-{i}") for i in range(2)]
    assert 429 in [r.status_code for r in after], [r.status_code for r in after]
    assert int(next(r for r in after if r.status_code == 429).headers["retry-after"]) >= 1


def test_the_brake_ends_and_a_success_clears_it(mock_services, mock_registry, monkeypatch, db_engine):
    uid = _add_user(db_engine, "victima", "member")
    _configure_app_mocks(mock_registry, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        for i in range(6):
            _guess(c, f"mala-{i}")
    with Session(db_engine) as s:  # pasa el tiempo de espera
        user = s.get(UserRecord, uid)
        assert user.failed_logins == 6
        user.login_blocked_until = datetime.now(UTC) - timedelta(seconds=1)
        s.add(user)
        s.commit()
    with TestClient(app, client=("127.0.0.3", 50000)) as c:
        assert _guess(c, PASSWORD).status_code == 201
    with Session(db_engine) as s:
        user = s.get(UserRecord, uid)
        assert (user.failed_logins, user.login_blocked_until) == (0, None)


def test_a_name_that_does_not_exist_leaves_nothing_on_disk(mock_services, mock_registry, monkeypatch, db_engine):
    """Lo tecleado como usuario puede ser una contraseña: solo se cuenta en la fila de una cuenta que existe."""
    _add_user(db_engine, "victima", "member")
    _configure_app_mocks(mock_registry, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        for i in range(3):
            _guess(c, "mala", username=f"no-existe-{i}")
    with Session(db_engine) as s:
        assert [u.failed_logins for u in s.exec(select(UserRecord)).all()] == [0]


def test_guesses_at_once_are_all_counted(mock_services, mock_registry, monkeypatch, db_engine):
    """Varias a la vez no pasan todas con el contador a cero: cada intento se cuenta antes de comprobarlo."""
    _add_user(db_engine, "victima", "member")
    _configure_app_mocks(mock_registry, monkeypatch)
    n = 12
    start = threading.Barrier(n)
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        def guess(i: int) -> int:
            start.wait()
            return _guess(c, f"mala-{i}").status_code

        with ThreadPoolExecutor(n) as pool:
            codes = list(pool.map(guess, range(n)))
    assert codes.count(401) <= 6 and set(codes) <= {401, 429}, codes


def test_the_machine_lifts_the_brake_with_a_new_password(mock_services, mock_registry, monkeypatch, db_engine):
    """Quien olvidó la suya y la probó de más: la provisional de la CLI sirve ya, sin esperar."""
    uid = _add_user(db_engine, "victima", "member")
    _configure_app_mocks(mock_registry, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        for i in range(9):
            _guess(c, f"mala-{i}")
        r = c.put(f"/home/users/{uid}/password", json={"password": "provisional larga"},
                  headers={"x-admin-token": ADMIN_TOKEN})
        assert r.status_code == 204, r.text
    with TestClient(app, client=("127.0.0.4", 50000)) as c:  # desde su aparato
        r = c.post("/auth/login", json={"username": "victima", "password": "provisional larga",
                                         "new_password": "la mía de verdad", "device_name": "Móvil"})
    assert r.status_code == 201, r.text


def _change(c: TestClient, token: str, current: str):
    return c.put("/auth/me/password", json={"current_password": current, "new_password": "otra frase bastante larga"},
                 headers={"authorization": f"Bearer {token}"})


def test_the_current_password_counts_on_the_same_brake(mock_services, mock_registry, monkeypatch, db_engine):
    """Con un token robado, la contraseña actual (`PUT /auth/me/password`) no da intentos libres: sus
    fallos quedan en la cuenta y, tras un reinicio, el freno guardado la para como al login."""
    uid = _add_user(db_engine, "victima", "member")
    _configure_app_mocks(mock_registry, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        token = _guess(c, PASSWORD).json()["token"]
        assert [_change(c, token, f"mala-{i}").status_code for i in range(3)] == [403] * 3
    with Session(db_engine) as s:
        user = s.get(UserRecord, uid)
        assert user.failed_logins == 3
        user.failed_logins, user.login_blocked_until = 12, datetime.now(UTC) + timedelta(seconds=300)
        s.add(user)
        s.commit()
    with TestClient(app, client=("127.0.0.2", 50000)) as c:  # otro arranque, y otra IP
        assert _change(c, token, "mala-tras-reinicio").status_code == 429
        assert _change(c, token, PASSWORD).status_code == 429  # ni con la buena, mientras dure


def test_guesses_at_once_on_the_current_password_after_a_restart(mock_services, mock_registry, monkeypatch, db_engine):
    """Como el login: tras un reinicio, con muchos fallos guardados y la última espera cumplida, varias
    `PUT /auth/me/password` a la vez prueban una contraseña y vuelven a frenar (la fila se relee de uno en uno)."""
    uid = _add_user(db_engine, "victima", "member")
    _configure_app_mocks(mock_registry, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        token = _guess(c, PASSWORD).json()["token"]
    with Session(db_engine) as s:
        user = s.get(UserRecord, uid)
        user.failed_logins, user.login_blocked_until = 20, datetime.now(UTC) - timedelta(seconds=1)
        s.add(user)
        s.commit()
    real = auth_routes.verify_password

    def slow(given, hashed):  # un scrypt lento: todas pasan la puerta antes de que cuente el primero
        time.sleep(0.2)
        return real(given, hashed)

    monkeypatch.setattr(auth_routes, "verify_password", slow)
    start = threading.Barrier(8)
    with TestClient(app, client=("127.0.0.2", 50000)) as c:  # otro arranque: el limitador en memoria, vacío

        def guess(i: int) -> int:
            start.wait()
            return _change(c, token, f"mala-{i}").status_code

        with ThreadPoolExecutor(8) as pool:
            codes = list(pool.map(guess, range(8)))
    assert codes.count(403) <= 1, codes
