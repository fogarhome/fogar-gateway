# ruff: noqa: F401, F811 — fixtures de otros tests del repo
"""Un código abierto desde el aparato personal de una persona deja de valer si ese aparato se
retira o se desactiva antes del canje: se revalida a la persona y también al aparato. Datos falsos:
el `w` de test_roles.py."""

import pytest

from tests.integration.test_auth import PASSWORD
from tests.integration.test_person_agents import ADMIN, world
from tests.integration.test_roles import w

HTTPS = {"x-forwarded-proto": "https"}  # el `client` de pruebas parece un proxy en la máquina


def _opened_from_admis_panel(client) -> tuple[str, str]:
    login = client.post("/auth/login", headers=HTTPS, json={
        "username": "admi", "password": PASSWORD, "device_name": "panel de Admi", "scopes": ADMIN})
    assert login.status_code == 201, login.text
    h = {"authorization": f"Bearer {login.json()['token']}"}
    opened = client.post("/home/pairing", json={"name": "Tele",
                                                "scopes": ["conversations:write", "home:control"]},
                         headers=h)
    assert opened.status_code == 201, opened.text
    return login.json()["client_id"], opened.json()["code"]


@pytest.mark.parametrize("how", ["retire", "disable"])
def test_a_code_opened_from_a_revoked_device_stops_working(client, w, how):
    device, code = _opened_from_admis_panel(client)
    if how == "retire":
        r = client.delete(f"/home/devices/{device}", headers=w.sito)
    else:
        r = client.patch(f"/home/devices/{device}", json={"is_active": False}, headers=w.sito)
    assert r.status_code in (200, 204), r.text
    redeemed = client.post("/pair", json={"code": code})
    assert redeemed.status_code == 400, redeemed.text


def test_a_code_opened_from_an_active_device_still_works(client, w):
    _, code = _opened_from_admis_panel(client)
    assert client.post("/pair", json={"code": code}).status_code == 201
