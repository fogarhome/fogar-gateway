"""`fogar-gw pair` (#317): abre un código y espera a que un cliente lo use."""

import json

import pytest
from click.testing import CliRunner

from fogar_gateway.cli import pair as pair_mod
from fogar_gateway.cli.app import cli
from tests.fakes.cli_api import FakeApi

ITEM = {"id": "p1", "code": "482913", "expires_at": "2026-11-08T17:10:00+00:00",
        "state": "open", "template": {}}
POLL = ("GET", "/home/pairing/p1")


class PollingApi(FakeApi):
    """Como FakeApi, pero el sondeo devuelve los estados en orden (o lanza lo que se le dé)."""

    def __init__(self, states, responses=None):
        super().__init__({("POST", "/home/pairing"): ITEM,
                          ("GET", "/home"): {"name": "mi-servidor"}, ("GET", "/home/devices"): [],
                          ("DELETE", "/home/pairing/p1"): None, **(responses or {})})
        self.states = list(states)

    def request(self, method, path, body=None, accept=()):
        if (method, path) == POLL:
            self.calls.append((method, path, body))
            state = self.states.pop(0)
            if isinstance(state, BaseException):
                raise state
            return {**ITEM, **state}
        if isinstance(self.responses.get((method, path)), BaseException):
            self.calls.append((method, path, body))
            raise self.responses[(method, path)]
        return super().request(method, path, body)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(pair_mod, "_sleep", lambda s: None)


def run(*args):
    return CliRunner().invoke(cli, list(args))


@pytest.mark.parametrize("home", [pair_mod.api.ApiError("forbidden"), [], {"id": "h"}, {"name": 3}],
                         ids=["forbidden", "not-a-dict", "no-name", "name-not-text"])
def test_pair_without_home_name_still_shows_code(use_api, home):
    # sin nombre de casa (sin permiso, o una respuesta con otra forma, #426): el código se
    # muestra igual, sin la frase «con la casa»
    use_api(PollingApi([{"state": "used", "client_id": "c0ffee00-1", "client_name": "tele"}],
                       responses={("GET", "/home"): home}))
    r = run("pair", "--type", "screen")
    assert r.exit_code == 0, r.output
    assert "482 913" in r.output and "con la casa" not in r.output


def test_pair_shows_code_and_waits_until_used(use_api):
    fake = use_api(PollingApi([{}, {}, {"state": "used", "client_id": "c0ffee00-1",
                                      "client_name": "tele"}]))
    r = run("pair", "--type", "screen")
    assert r.exit_code == 0, r.output
    assert "482 913" in r.output and "con la casa «mi-servidor»" in r.output
    assert "Cliente «tele» emparejado (id c0ffee00)" in r.output
    assert [c[:2] for c in fake.calls].count(POLL) == 3


@pytest.mark.parametrize("state,word", [("expired", "caducado"), ("cancelled", "anulado")])
def test_pair_closed_without_use_exits_1(use_api, state, word):
    use_api(PollingApi([{"state": state}]))
    r = run("pair")
    assert r.exit_code == 1
    assert word in r.output


def test_pair_burned_code_says_so_instead_of_a_plain_cancel(use_api):
    """#340: a burn by failed attempts is not worded like the admin's own cancel."""
    use_api(PollingApi([{}, {"state": "cancelled", "burned": True}]))
    r = run("pair")
    assert r.exit_code == 1
    assert "quemado" in r.output and "fogar-gw logs" in r.output
    assert "/home/audit" in r.output and "pairing.burn" in r.output
    assert "sido anulado" not in r.output


def test_pair_ctrl_c_cancels_code(use_api):
    fake = use_api(PollingApi([{}, KeyboardInterrupt()]))
    r = run("pair")
    assert r.exit_code == 1
    assert "Código anulado" in r.output
    assert ("DELETE", "/home/pairing/p1", None) in fake.calls


def test_pair_error_while_waiting_cancels_code(use_api):
    from fogar_gateway.cli.api import ApiError

    fake = use_api(PollingApi([{}, ApiError("El gateway no responde", 3)]))
    r = run("pair")
    assert r.exit_code == 3
    assert ("DELETE", "/home/pairing/p1", None) in fake.calls


def test_pair_no_wait_json(use_api):
    fake = use_api(PollingApi([]))
    r = run("--json", "pair", "--no-wait")
    assert r.exit_code == 0, r.output
    assert json.loads(r.output) == {"id": "p1", "code": "482913", "expires_at": ITEM["expires_at"],
                                    "scopes": ["conversations:write"]}
    assert [c[0] for c in fake.calls] == ["POST"]


def test_pair_no_wait_text(use_api):
    use_api(PollingApi([]))
    r = run("pair", "--no-wait")
    assert r.exit_code == 0
    assert "482 913" in r.output and "Caduca" in r.output


def test_pair_set_rejects_unknown_field(use_api):
    fake = use_api(PollingApi([]))
    r = run("pair", "--set", "tts_vocie=ef_dora")
    assert r.exit_code == 2
    assert "tts_vocie" in r.output
    assert fake.calls == []


def test_pair_template_body(use_api):
    fake = use_api(PollingApi([]))
    r = run("pair", "--no-wait", "--name", "tele", "--type", "screen", "--agent", "j-assistant",
            "--allowed-agent", "j-assistant", "--set", "tts_voice=ef_dora",
            "--set", "push_enabled:=false")
    assert r.exit_code == 0, r.output
    assert fake.calls[0] == ("POST", "/home/pairing", {
        "name": "tele", "client_type": "screen", "default_agent": "j-assistant",
        "allowed_agents": ["j-assistant"], "tts_voice": "ef_dora", "push_enabled": False})


def test_pair_scopes_go_in_the_template_and_are_shown(use_api):
    # #410: el administrador elige qué concede el código; un aparato del hogar, nunca home:admin.
    item = {**ITEM, "template": {"scopes": ["conversations:write", "home:read"]}}
    fake = use_api(PollingApi([], responses={("POST", "/home/pairing"): item}))
    r = run("pair", "--no-wait", "--scope", "conversations:write", "--scope", "home:read")
    assert r.exit_code == 0, r.output
    assert fake.calls[0][2] == {"scopes": ["conversations:write", "home:read"]}
    assert "conversations:write, home:read" in r.output
    assert run("pair", "--no-wait", "--scope", "home:admin").exit_code == 2


def route(kind, url, **kw):
    return {"kind": kind, "url": url, "https": url.startswith("https"), "status": "unverified",
            "detail": "", "recommended": False, **kw}


TS = route("tailscale_https", "https://casa.tail1234.ts.net/", status="ok", recommended=True)
LAN = route("lan", "http://192.168.1.5:8004/")
CONFLICT = route("tailscale", "https://casa.tail1234.ts.net:8004/", status="conflict")
ACCESS = ("GET", "/system/access")
STATE = ("GET", "/system/state")


def test_pair_ha_shows_the_tailnet_address(use_api):
    # #481: con HTTPS en la tailnet, la dirección es el ts.net; la LAN queda detrás y no se nombra,
    # y ni se mira el mDNS (no cruza la tailnet)
    fake = use_api(PollingApi([], responses={ACCESS: {"routes": [TS, LAN]}}))
    r = run("pair", "--no-wait", "--type", "ha")
    assert r.exit_code == 0, r.output
    assert "Dirección en Home Assistant: https://casa.tail1234.ts.net\n" in r.output
    assert "192.168" not in r.output and "Descubiertos" not in r.output
    assert STATE not in [c[:2] for c in fake.calls]


def test_pair_ha_falls_back_to_the_lan_and_mentions_mdns(use_api):
    lan = {**LAN, "recommended": True}
    use_api(PollingApi([], responses={ACCESS: {"routes": [lan]}, STATE: {"mdns": {"state": "announced"}}}))
    r = run("pair", "--no-wait", "--type", "ha")
    assert "Dirección en Home Assistant: http://192.168.1.5:8004 o búscalo en Descubiertos" in r.output
    use_api(PollingApi([], responses={ACCESS: {"routes": [lan]}, STATE: {"mdns": {"state": "off"}}}))
    r = run("pair", "--no-wait", "--type", "ha")
    assert "http://192.168.1.5:8004\n" in r.output and "Descubiertos" not in r.output


def test_pair_ha_skips_a_conflict_for_the_next_usable_route(use_api):
    use_api(PollingApi([], responses={ACCESS: {"routes": [CONFLICT, LAN]}, STATE: {"mdns": {"state": "off"}}}))
    r = run("pair", "--no-wait", "--type", "ha")
    assert "Dirección en Home Assistant: http://192.168.1.5:8004\n" in r.output and "ts.net" not in r.output


@pytest.mark.parametrize("routes, shown", [
    ([CONFLICT, LAN], "192.168"), ([CONFLICT], "Sin dirección recomendable"),
    ([TS, CONFLICT], "casa.tail1234.ts.net\n")], ids=["with-lan", "alone", "with-new-serve"])
def test_pair_ha_tells_to_move_the_old_serve(use_api, routes, shown):
    # #470: solo queda el serve antiguo en el puerto del gateway: ahora o tras reiniciar no arranca
    use_api(PollingApi([], responses={ACCESS: {"routes": routes}, STATE: {"mdns": {"state": "off"}}}))
    r = run("pair", "--no-wait", "--type", "ha")
    assert shown in r.output
    assert ("fogar-gw access setup" in r.output) is (TS not in routes)


@pytest.mark.parametrize("routes", [[], [{**CONFLICT, "recommended": True}]],
                         ids=["none", "conflict-marked-recommended"])
def test_pair_ha_never_shows_a_route_in_conflict(use_api, routes):
    use_api(PollingApi([], responses={ACCESS: {"routes": routes}}))
    r = run("pair", "--no-wait", "--type", "ha")
    assert r.exit_code == 0, r.output
    assert "482 913" in r.output and "Sin dirección recomendable" in r.output
    assert "ts.net" not in r.output and "192.168" not in r.output


def test_pair_ha_gives_the_slow_access_probe_more_than_the_default_timeout(use_api):
    # /system/access con la caché vacía sondea cada vía: con los 5 s de la CLI no salía dirección
    class Timed(PollingApi):
        def __init__(self, *args, **kw):
            super().__init__(*args, **kw)
            self.seen: dict[str, float] = {}

        def request(self, method, path, body=None, accept=()):
            self.seen[path] = self.timeout
            return super().request(method, path, body, accept)

    fake = use_api(Timed([], responses={ACCESS: {"routes": [{**LAN, "recommended": True}]},
                                        STATE: {"mdns": {"state": "off"}}}))
    assert run("pair", "--no-wait", "--type", "ha").exit_code == 0
    assert fake.seen["/system/access"] == pair_mod.ACCESS_TIMEOUT_S > 5.0
    assert fake.seen["/system/state"] == fake.timeout == 5.0  # y lo restaura


def test_pair_ha_keeps_the_address_when_the_state_read_fails(use_api):
    lan = {**LAN, "recommended": True}
    use_api(PollingApi([], responses={ACCESS: {"routes": [lan]}, STATE: pair_mod.api.ApiError("no")}))
    r = run("pair", "--no-wait", "--type", "ha")
    assert r.exit_code == 0, r.output
    assert "Dirección en Home Assistant: http://192.168.1.5:8004\n" in r.output
    assert "Descubiertos" not in r.output


def test_pair_ha_skips_a_public_url_behind_cloudflare_access(use_api):
    # la integración de HA no atraviesa un Access: se salta la `protected` aunque sea la recomendada
    public = route("public", "https://casa.example.com/", status="protected", recommended=True)
    use_api(PollingApi([], responses={ACCESS: {"routes": [public, {**TS, "recommended": False}, LAN]}}))
    r = run("pair", "--no-wait", "--type", "ha")
    assert "Dirección en Home Assistant: https://casa.tail1234.ts.net\n" in r.output
    assert "example.com" not in r.output
    use_api(PollingApi([], responses={ACCESS: {"routes": [public]}}))
    r = run("pair", "--no-wait", "--type", "ha")
    assert "Sin dirección recomendable" in r.output and "example.com" not in r.output


def test_pair_ha_without_readable_routes_still_shows_the_code(use_api):
    use_api(PollingApi([], responses={ACCESS: pair_mod.api.ApiError("no")}))
    r = run("pair", "--no-wait", "--type", "ha")
    assert r.exit_code == 0, r.output
    assert "482 913" in r.output and "Sin dirección recomendable" in r.output


def test_pair_ha_json_carries_the_address_and_other_types_do_not_ask(use_api):
    use_api(PollingApi([], responses={ACCESS: {"routes": [TS]}}))
    r = run("--json", "pair", "--no-wait", "--type", "ha")
    assert json.loads(r.output)["address"] == "https://casa.tail1234.ts.net"
    fake = use_api(PollingApi([]))  # sin respuesta para /system/access: si lo pidiera, KeyError
    assert run("pair", "--no-wait", "--type", "screen").exit_code == 0
    assert ACCESS not in [c[:2] for c in fake.calls]


def test_pair_type_ha_proposes_the_bridge_scopes(use_api):
    # #457: un aparato ha sin --scope propone también homeassistant:bridge (y #471 home:announce)
    fake = use_api(PollingApi([], responses={ACCESS: {"routes": []}}))
    r = run("pair", "--no-wait", "--type", "ha")
    assert r.exit_code == 0, r.output
    assert fake.calls[0][2] == {"client_type": "ha", "scopes": [
        "conversations:read", "conversations:write", "home:read", "homeassistant:bridge",
        "home:announce"]}
    # con --scope se suma a los del puente (sin él, /ws/ha cierra con 4011); otro tipo no los propone
    fake = use_api(PollingApi([], responses={ACCESS: {"routes": []}}))
    run("pair", "--no-wait", "--type", "ha", "--scope", "conversations:write", "--scope", "home:control")
    assert fake.calls[0][2]["scopes"] == [
        "conversations:read", "conversations:write", "home:read", "homeassistant:bridge",
        "home:announce", "home:control"]
    fake = use_api(PollingApi([]))
    run("pair", "--no-wait", "--type", "screen")
    assert "scopes" not in fake.calls[0][2]


DEVICES = ("GET", "/home/devices")


def test_pair_ha_warns_that_it_replaces_the_paired_one(use_api):
    bridge = ["conversations:write", "homeassistant:bridge"]
    devices = [{"name": "Casa HA", "client_type": "ha", "user_id": None, "scopes": bridge},
               {"name": "Agente HA", "client_type": "ha", "user_id": None, "scopes": ["conversations:write"]},
               {"name": "Tele", "client_type": "screen", "user_id": None, "scopes": bridge},
               {"name": "HA de Ana", "client_type": "ha", "user_id": "u1", "scopes": bridge}]
    use_api(PollingApi([], responses={ACCESS: {"routes": []}, DEVICES: devices}))
    r = run("pair", "--no-wait", "--type", "ha")
    assert r.exit_code == 0, r.output
    assert "Sustituye al Home Assistant emparejado ahora (Casa HA)" in r.output
    assert "Tele" not in r.output and "HA de Ana" not in r.output
    assert "Agente HA" not in r.output  # un `ha` sin puente (token /v1) no se retira


def test_pair_ha_says_nothing_without_a_previous_one_or_another_type(use_api):
    use_api(PollingApi([], responses={ACCESS: {"routes": []}}))
    assert "Sustituye" not in run("pair", "--no-wait", "--type", "ha").output
    use_api(PollingApi([], responses={DEVICES: pair_mod.api.ApiError("no"), ACCESS: {"routes": []}}))
    assert "Sustituye" not in run("pair", "--no-wait", "--type", "ha").output  # no se pudo leer
    fake = use_api(PollingApi([], responses={DEVICES: [{"name": "Casa HA", "client_type": "ha", "user_id": None}]}))
    assert "Sustituye" not in run("pair", "--no-wait", "--type", "screen").output
    assert DEVICES not in [c[:2] for c in fake.calls]
