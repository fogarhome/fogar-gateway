"""enable_serve: activar `tailscale serve` sin pisar nada."""

import pytest

from fogar_gateway.cli.access import disable_serve, enable_serve


@pytest.fixture
def make_ts(tmp_path):
    def make(stdout: str = "", stderr: str = "", code: int = 0, record: bool = False) -> str:
        script = tmp_path / "tailscale"
        rec = f'printf "%s\\n" "$@" > {tmp_path}/argv\n' if record else ""
        script.write_text(f"#!/bin/sh\n{rec}echo '{stdout}'\necho '{stderr}' >&2\nexit {code}\n")
        script.chmod(0o755)
        return str(script)

    return make


def test_enable_serve_ok(make_ts):
    assert enable_serve(443, 8004, make_ts()) == ("ok", "")


def test_enable_serve_permission(make_ts):
    exe = make_ts(stderr="Access denied: serve config denied", code=1)
    assert enable_serve(443, 8004, exe) == ("permission", "")


def test_enable_serve_operator_flag(make_ts):
    assert enable_serve(443, 8004, make_ts(stderr="use sudo tailscale set --operator=$USER", code=1)) == ("permission", "")


def test_enable_serve_https_off(make_ts):
    exe = make_ts(stdout="Serve is not enabled. Visit:\nhttps://login.tailscale.com/f/serve?node=x\n", code=1)
    assert enable_serve(443, 8004, exe) == ("https_off", "https://login.tailscale.com/f/serve?node=x")


def test_enable_serve_error_shows_tailscale_reason(make_ts):
    exe = make_ts(stderr="error: foreground listener already exists for port 443", code=1)
    assert enable_serve(443, 8004, exe) == ("error", "error: foreground listener already exists for port 443")


def test_enable_serve_error_without_output_keeps_exit_code(tmp_path):
    script = tmp_path / "tailscale"
    script.write_text("#!/bin/sh\nexit 1\n")
    script.chmod(0o755)
    assert enable_serve(443, 8004, str(script)) == ("error", "exit 1")


def test_enable_serve_missing_binary():
    assert enable_serve(443, 8004, "no-such-tailscale-xyz") == ("error", "FileNotFoundError")


def test_enable_serve_args(make_ts, tmp_path):
    enable_serve(8443, 8004, make_ts(record=True))
    assert (tmp_path / "argv").read_text().split() == ["serve", "--bg", "--https=8443", "http://127.0.0.1:8004"]


def test_enable_serve_timeout_keeps_the_login_link(tmp_path):
    script = tmp_path / "tailscale"
    script.write_text("#!/bin/sh\necho 'Visit: https://login.tailscale.com/f/serve?node=x'\nexec sleep 5\n")
    script.chmod(0o755)
    assert enable_serve(443, 8004, str(script), timeout=0.5) == (
        "https_off", "https://login.tailscale.com/f/serve?node=x")


def test_enable_serve_timeout_without_link(tmp_path):
    script = tmp_path / "tailscale"
    script.write_text("#!/bin/sh\nexec sleep 5\n")
    script.chmod(0o755)
    assert enable_serve(443, 8004, str(script), timeout=0.3) == ("error", "TimeoutExpired")


def test_disable_serve_args_and_ok(make_ts, tmp_path):
    assert disable_serve(8004, make_ts(record=True)) == ("ok", "")
    assert (tmp_path / "argv").read_text().split() == ["serve", "--https=8004", "off"]


def test_disable_serve_errors_never_raise(make_ts, tmp_path):
    assert disable_serve(8004, make_ts(stderr="serve config denied", code=1)) == ("error", "serve config denied")
    assert disable_serve(8004, "no-such-tailscale-xyz") == ("error", "FileNotFoundError")
    script = tmp_path / "slow"
    script.write_text("#!/bin/sh\nexec sleep 5\n")
    script.chmod(0o755)
    assert disable_serve(8004, str(script), timeout=0.3) == ("error", "TimeoutExpired")
