"""`fogar-gw access setup`: el paso «¿Cómo vas a entrar a Fogar?».

Nunca toca Tailscale ni sudo de verdad: `tailscale_status`, `serve_status`, `enable_serve`,
`disable_serve` y `subprocess.run` van parcheados; las preguntas de questionary salen de una cola.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import questionary
from click.testing import CliRunner
from dotenv import dotenv_values

from fogar_gateway import access as access_mod
from fogar_gateway.cli import access as cli_access
from fogar_gateway.cli import app, output

ADMIN = "admin-token-largo-0123456789"
DNS = "casa.tail1234.ts.net"
RUNNING = {"BackendState": "Running", "Self": {"DNSName": f"{DNS}."}}


def _serve(port: int, proxy: str = "http://127.0.0.1:8004") -> dict:
    return {"TCP": {str(port): {"HTTPS": True}},
            "Web": {f"{DNS}:{port}": {"Handlers": {"/": {"Proxy": proxy}}}}}


def _both(a: dict, b: dict) -> dict:
    return {"TCP": {**a["TCP"], **b["TCP"]}, "Web": {**a["Web"], **b["Web"]}}


OURS = _serve(443)
OLD = _serve(8004)  # el de antes de #470: serve en el mismo puerto que el gateway
OTHER = "http://127.0.0.1:9999"
_ALL = (443, 8443, *cli_access.SERVE_PORTS)
ALL_BUSY = {"TCP": {str(p): {"HTTPS": True} for p in _ALL},
            "Web": {f"{DNS}:{p}": {"Handlers": {"/": {"Proxy": OTHER}}} for p in _ALL}}


@pytest.fixture()
def st(monkeypatch, tmp_path):
    """Base con config.env, Tailscale en marcha sin serve y una terminal de mentira."""
    monkeypatch.setenv("FOGAR_GATEWAY_HOME", str(tmp_path))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("PUBLIC_URLS", raising=False)
    env = tmp_path / "config.env"
    env.write_text(f"ADMIN_TOKEN={ADMIN}\n")
    s = SimpleNamespace(env=env, queue=[], asked=[], status=RUNNING, serve={},
                        enable=[("ok", "")], enabled=[], disable=[("ok", "")], disabled=[], sudo=[], listening=True,
                        verify=("ok", ""))
    monkeypatch.setattr(output, "_stdin_isatty", lambda: True)
    monkeypatch.setattr(access_mod, "tailscale_status", lambda exe="tailscale": s.status)
    monkeypatch.setattr(access_mod, "serve_status", lambda exe="tailscale": s.serve)

    def enable(port, gw_port, exe="tailscale", timeout=15):
        s.enabled.append((port, gw_port))
        return s.enable.pop(0)

    def disable(port, exe="tailscale", timeout=15):
        s.disabled.append(port)
        return s.disable.pop(0)

    monkeypatch.setattr(cli_access, "enable_serve", enable)
    monkeypatch.setattr(cli_access, "disable_serve", disable)
    monkeypatch.setattr(cli_access.subprocess, "run", lambda cmd, **kw: s.sudo.append(cmd))
    monkeypatch.setattr(cli_access, "gateway_instance_id", lambda url: "abc" if s.listening else None)
    monkeypatch.setattr(access_mod, "collect", lambda *a, **k: [])
    monkeypatch.setattr(access_mod, "verify", lambda url, iid, timeout=4.0: s.verify)  # https del serve

    def question(kind):
        class _Q:
            def __init__(self, message, *args, **kwargs):
                self.kwargs = kwargs
                s.asked.append((kind, message, kwargs))

            def ask(self):
                answer = s.queue.pop(0) if s.queue else None
                validate = self.kwargs.get("validate")
                if kind == "text" and validate and answer is not None:
                    assert validate(answer) is True, validate(answer)
                return answer
        return _Q

    for kind in ("select", "text", "confirm"):
        monkeypatch.setattr(questionary, kind, question(kind))
    return s


def setup():
    return CliRunner().invoke(app.cli, ["access", "setup"])


def test_unreadable_serve_status_is_left_alone(st):
    st.serve = None
    st.queue = ["tailscale"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert "No puedo leer `tailscale serve status`: no lo toco." in r.output
    assert st.enabled == []


def test_setup_offers_one_choice_with_four_ways(st):
    st.queue = ["lan"]
    r = setup()
    assert r.exit_code == 0, r.output
    kind, message, kw = st.asked[0]
    # Una sola elección (#328): con casillas no quedaba claro qué se había elegido.
    assert kind == "select" and message == "¿Desde dónde vas a entrar a Fogar?"
    assert [c.value for c in kw["choices"]] == ["lan", "tailscale", "domain", "tailscale+domain"]
    assert kw["choices"][0].title == "Desde casa (red local)" and kw["default"] == "lan"
    assert st.enabled == [] and "PUBLIC_URLS" not in dotenv_values(st.env)
    assert "Acceso: desde casa." in r.output


def test_setup_summary_says_what_was_left_ready(st):
    st.serve = OURS
    st.queue = ["tailscale+domain", "https://fogar.example.com"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert "Acceso: desde casa, con Tailscale y con tu dominio." in r.output


def test_setup_summary_leaves_out_a_skipped_tailscale(st):
    st.queue = ["tailscale", False]  # no quiere activar `tailscale serve`
    r = setup()
    assert r.exit_code == 0, r.output
    assert "Tailscale queda sin activar" in r.output and "Acceso: desde casa." in r.output


def test_setup_saves_public_url(st):
    st.queue = ["domain", "https://fogar.example.com"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert dotenv_values(st.env)["PUBLIC_URLS"] == "https://fogar.example.com/"
    assert "Haz que apunte a http://localhost:8004" in r.output


def test_setup_rejects_bad_domain_in_prompt(st):
    st.queue = ["domain", "https://fogar.example.com"]
    setup()
    validate = next(kw for k, _, kw in st.asked if k == "text")["validate"]
    assert validate("http://fogar.example.com") is not True
    assert validate("") is not True


def test_setup_keeps_existing_public_urls(st):
    st.env.write_text(f"ADMIN_TOKEN={ADMIN}\nPUBLIC_URLS=https://a.example.com/\n")
    st.queue = ["domain", "https://b.example.com, https://a.example.com"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert dotenv_values(st.env)["PUBLIC_URLS"] == "https://a.example.com/,https://b.example.com/"


def test_setup_serve_already_on_does_nothing(st):
    st.serve = OURS
    st.queue = ["tailscale"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == []
    assert f"Ya está: https://{DNS}/" in r.output
    assert not [a for a in st.asked if a[0] == "confirm"]  # ni pregunta


def _mi_servidor() -> dict:
    return json.loads((Path(__file__).parent.parent / "fixtures" / "tailscale_serve_mi_servidor.json").read_text())


def test_setup_serves_on_8444_when_free(st):
    st.queue = ["tailscale", True]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [(8444, 8004)] and st.disabled == []  # nunca el 443 ni el 8443
    assert f"Listo: https://{DNS}:8444/" in r.output
    # El gateway sigue en el 8004: ya no se avisa de que su HTTP deja de responder.
    assert "dejará de responder" not in r.output and "sigue en el 8004" in r.output


def test_setup_skips_busy_ports_in_order(st):
    st.serve = _both(_mi_servidor(), _serve(8444, OTHER))  # 8443 y 8444 ocupados
    st.queue = ["tailscale", True]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [(8445, 8004)]
    assert f"Listo: https://{DNS}:8445/" in r.output


def test_setup_serve_on_8004_of_ours_with_the_gateway_listening_is_fine(st):
    st.serve = OLD  # 5.2.1: tailscaled solo ocupa la IP de la tailnet y el gateway arranca bien
    st.queue = ["tailscale"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [] and st.disabled == [] and not [a for a in st.asked if a[0] == "confirm"]
    assert f"Ya está: https://{DNS}:8004/" in r.output and "arrancar" not in r.output


def test_setup_serve_on_8004_that_does_not_answer_https_is_moved(st):
    st.serve = OLD  # el gateway escucha, pero tailscaled solo coge el 8004 por IPv6: error TLS por IPv4
    st.verify = ("inalcanzable", "tls")
    st.queue = ["tailscale", True]
    r = setup()
    assert r.exit_code == 0, r.output
    assert "Ya está" not in r.output and "y no responde por HTTPS" in r.output
    assert st.enabled == [(8444, 8004)] and st.disabled == [8004]
    assert f"Listo: https://{DNS}:8444/" in r.output


def test_setup_serve_on_8004_that_does_not_answer_https_without_terminal_only_explains(st, capsys):
    st.serve = OLD
    st.verify = ("inalcanzable", "tls")
    assert cli_access._tailscale(output.Out(False), False, 8004) is True
    assert "no responde por HTTPS" in capsys.readouterr().out
    assert st.enabled == [] and st.disabled == [] and st.asked == []


def test_setup_warns_but_never_touches_a_foreign_serve_on_the_gateway_port(st):
    st.serve = _serve(8004, OTHER)  # otro servicio en el 8004 de la tailnet: impide arrancar al gateway
    st.queue = ["tailscale", True]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [(8444, 8004)] and st.disabled == []  # el nuevo sí; el ajeno, nunca
    assert f"El 8004 de la tailnet ya sirve {OTHER}: puede impedir que el gateway arranque" in r.output


def test_setup_foreign_serve_on_the_gateway_port_with_ours_elsewhere_only_warns(st):
    st.serve = _both(OURS, _serve(8004, OTHER))
    st.queue = ["tailscale"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [] and st.disabled == [] and not [a for a in st.asked if a[0] == "confirm"]
    assert "puede impedir que el gateway arranque" in r.output and f"Ya está: https://{DNS}/" in r.output


def test_setup_half_migration_with_the_gateway_listening_has_nothing_to_do(st):
    st.serve = _both(OLD, OURS)
    st.queue = ["tailscale"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [] and st.disabled == [] and "Queda otro" not in r.output
    assert f"Ya está: https://{DNS}/" in r.output


def test_setup_half_migration_offers_only_turning_off_the_old_one(st):
    st.listening = False  # sin poder comprobar que el gateway escucha, el viejo sí es un riesgo
    st.serve = _both(OLD, OURS)  # el nuevo activo y el viejo sin apagar (¿el off falló?)
    st.queue = ["tailscale", True]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [] and st.disabled == [8004]
    assert "Queda otro `tailscale serve` en el 8004" in r.output and "Apagado" in r.output


def test_setup_half_migration_declined_or_failed_changes_nothing_else(st):
    st.listening = False
    st.serve = _both(OLD, OURS)
    st.disable = [("error", "denied")]
    st.queue = ["tailscale", True]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [] and st.disabled == [8004]
    assert "tailscale serve --https=8004 off" in r.output and "denied" in r.output
    assert "Acceso: desde casa y con Tailscale." in r.output


def test_half_migration_without_terminal_only_explains(st, capsys):
    st.listening = False
    st.serve = _both(OLD, OURS)
    assert cli_access._tailscale(output.Out(False), False, 8004) is True
    assert "puede no arrancar" in capsys.readouterr().out
    assert st.enabled == [] and st.disabled == [] and st.asked == []


def test_setup_migration_failing_to_enable_still_reports_tailscale(st):
    st.listening = False
    st.serve = OLD  # el viejo sigue sirviendo HTTPS aunque el nuevo falle
    st.enable = [("error", "boom")]
    st.queue = ["tailscale", True]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [(8444, 8004)] and st.disabled == []
    assert "Acceso: desde casa y con Tailscale." in r.output and "Tailscale queda sin activar" not in r.output


def test_setup_never_uses_443_nor_8443_even_if_busy(st):
    st.serve = _mi_servidor()  # la TV (Funnel) en el 8443; el 443 libre tampoco se usa
    st.queue = ["tailscale", True]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [(8444, 8004)] and st.disabled == []


def test_setup_touches_nothing_when_every_port_is_busy(st):
    st.serve = ALL_BUSY
    st.queue = ["tailscale", True]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [] and st.disabled == []
    assert all(f"El {p} de la tailnet ya sirve" in r.output for p in cli_access.SERVE_PORTS)
    assert "Tailscale queda sin activar" in r.output


def test_setup_migrates_the_old_serve_when_the_gateway_cannot_be_checked(st):
    st.listening = False  # gateway parado: no se sabe si arranca con el serve en su puerto
    st.serve = OLD
    st.queue = ["tailscale", True]
    r = setup()
    assert r.exit_code == 0, r.output
    assert "puede no arrancar" in r.output
    assert st.enabled == [(8444, 8004)] and st.disabled == [8004]
    assert f"Listo: https://{DNS}:8444/" in r.output
    assert "Acceso: desde casa y con Tailscale." in r.output


def test_setup_migration_goes_to_8445_when_8444_is_busy(st):
    st.listening = False
    st.serve = _both(OLD, _serve(8444, OTHER))
    st.queue = ["tailscale", True]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [(8445, 8004)] and st.disabled == [8004]


def test_setup_migration_declined_leaves_the_old_serve(st):
    st.listening = False
    st.serve = OLD
    st.queue = ["tailscale", False]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [] and st.disabled == []
    assert "Acceso: desde casa y con Tailscale." in r.output  # sigue sirviendo, aunque mal


def test_setup_migration_without_free_port_leaves_the_old_serve(st):
    st.listening = False
    st.serve = _both(OLD, ALL_BUSY)
    st.queue = ["tailscale"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [] and st.disabled == []


def test_setup_migration_reports_when_the_old_one_cannot_be_turned_off(st):
    st.listening = False
    st.serve = OLD
    st.disable = [("error", "denied")]
    st.queue = ["tailscale", True]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == [(8444, 8004)]
    assert "tailscale serve --https=8004 off" in r.output and "denied" in r.output


def test_migration_without_terminal_only_explains(st, capsys):
    st.listening = False
    st.serve = OLD
    assert cli_access._tailscale(output.Out(False), False, 8004) is True
    shown = capsys.readouterr().out
    assert "puede no arrancar" in shown and "no lo toco" in shown
    assert st.enabled == [] and st.disabled == [] and st.asked == []


@pytest.mark.parametrize("port", [443, 8443, 8444, 18443])
def test_setup_existing_serve_to_gateway_is_kept(st, port):
    st.serve = _serve(port)
    st.queue = ["tailscale"]
    r = setup()
    assert st.enabled == [] and st.disabled == []
    assert f"Ya está: https://{DNS}{'' if port == 443 else f':{port}'}/" in r.output


def test_setup_serve_declined_does_nothing(st):
    st.queue = ["tailscale", False]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.enabled == []


def test_setup_permission_offers_sudo_and_retries(st, monkeypatch):
    monkeypatch.setattr("fogar_gateway.cli.service.real_user", lambda: "sito")
    st.enable = [("permission", ""), ("ok", "")]
    st.queue = ["tailscale", True, "sudo"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert "sudo tailscale set --operator=sito" in r.output
    assert st.sudo == [["sudo", "tailscale", "set", "--operator=sito"]]
    assert st.enabled == [(8444, 8004), (8444, 8004)]  # un reintento


def test_setup_permission_retries_only_once(st):
    st.enable = [("permission", ""), ("permission", "")]
    st.queue = ["tailscale", True, "sudo"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert len(st.sudo) == 1 and len(st.enabled) == 2


def test_setup_permission_skip_runs_nothing(st):
    st.enable = [("permission", "")]
    st.queue = ["tailscale", True, "skip"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.sudo == [] and len(st.enabled) == 1


def test_setup_https_off_shows_link_and_retries(st):
    link = "https://login.tailscale.com/f/serve?node=abc"
    st.enable = [("https_off", link), ("ok", "")]
    st.queue = ["tailscale", True, "retry"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert link in r.output and len(st.enabled) == 2


def test_setup_tailscale_missing_shows_install_commands(st):
    st.status = None
    st.queue = ["tailscale", "skip"]
    r = setup()
    assert r.exit_code == 0, r.output
    assert "curl -fsSL https://tailscale.com/install.sh | sh" in r.output
    assert "sudo tailscale up" in r.output
    assert st.enabled == []


def test_setup_tailscale_redetects_after_install(st, monkeypatch):
    st.serve = OURS
    st.queue = ["tailscale", "retry"]
    seen = iter([None, None, RUNNING])  # la 1.ª, al mirar qué hay ya
    monkeypatch.setattr(access_mod, "tailscale_status", lambda exe="tailscale": next(seen))
    r = setup()
    assert r.exit_code == 0, r.output
    assert f"Ya está: https://{DNS}/" in r.output


def test_setup_needs_terminal(st, monkeypatch):
    monkeypatch.setattr(output, "_stdin_isatty", lambda: False)
    r = setup()
    assert r.exit_code == 1
    assert "terminal" in r.output and st.asked == []


def test_setup_ctrl_c_aborts(st):
    st.queue = [None]
    r = setup()
    assert r.exit_code == 1 and "Aborted!" in r.output


def test_setup_starts_from_what_is_already_there(st):
    st.serve = OURS  # `tailscale serve` ya lleva al gateway
    st.env.write_text(f"ADMIN_TOKEN={ADMIN}\nPUBLIC_URLS=https://a.example.com/\n")
    st.queue = ["lan"]  # elegir «Desde casa» no quita nada: el resumen lo dice
    r = setup()
    assert r.exit_code == 0, r.output
    assert st.asked[0][2]["default"] == "tailscale+domain"
    assert "Acceso: desde casa, con Tailscale y con tu dominio." in r.output
