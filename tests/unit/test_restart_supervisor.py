"""`services/supervisor.py`: who restarts the gateway and how, with `subprocess` and `os.kill`
mocked (a real restart would take the test run, or the developer's service, down). The module
references are replaced, never the real `subprocess`/`os` functions: other threads use them."""

import signal
import subprocess
from types import SimpleNamespace

import pytest

from fogar_gateway.services import supervisor

SYSTEMD_CGROUP = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/fogar-gateway.service\n"
SHELL_CGROUP = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-gnome-terminal.scope\n"


def fake_subprocess(run):
    return SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired)


@pytest.fixture
def cgroup(tmp_path):
    def make(text: str):
        path = tmp_path / "cgroup"
        path.write_text(text)
        return path

    return make


@pytest.fixture
def no_docker(tmp_path):
    return str(tmp_path / "no-dockerenv")


@pytest.fixture
def systemctl(monkeypatch):
    monkeypatch.setattr(supervisor, "shutil", SimpleNamespace(which=lambda name: f"/usr/bin/{name}"))


def test_systemd_needs_systemctl_or_the_answer_is_unsupported(cgroup, no_docker, monkeypatch):
    monkeypatch.setattr(supervisor, "shutil", SimpleNamespace(which=lambda name: None))
    assert supervisor.detect({"INVOCATION_ID": "abc"}, cgroup(SYSTEMD_CGROUP), no_docker) is None


def test_systemd_needs_invocation_id_and_its_own_unit(cgroup, no_docker, systemctl):
    assert supervisor.detect({"INVOCATION_ID": "abc"}, cgroup(SYSTEMD_CGROUP), no_docker) == "systemd"
    # a shell of a systemd session has an INVOCATION_ID too, but it is not our unit
    assert supervisor.detect({"INVOCATION_ID": "abc"}, cgroup(SHELL_CGROUP), no_docker) is None
    assert supervisor.detect({}, cgroup(SYSTEMD_CGROUP), no_docker) is None


def test_unreadable_cgroup_is_not_systemd(tmp_path, no_docker):
    assert supervisor.detect({"INVOCATION_ID": "abc"}, tmp_path / "missing", no_docker) is None


def test_docker_by_dockerenv(tmp_path, cgroup):
    marker = tmp_path / ".dockerenv"
    marker.write_text("")
    assert supervisor.detect({}, cgroup(SHELL_CGROUP), str(marker)) == "docker"


def test_systemd_restart_runs_the_fixed_argv(monkeypatch):
    seen = {}

    def run(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(supervisor, "shutil", SimpleNamespace(which=lambda name: f"/usr/bin/{name}"))
    monkeypatch.setattr(supervisor, "subprocess", fake_subprocess(run))
    assert supervisor.restart("systemd") is True
    assert seen["argv"] == ["/usr/bin/systemctl", "--user", "--no-block", "restart", "fogar-gateway.service"]
    assert seen["kwargs"]["timeout"] == supervisor.SYSTEMCTL_TIMEOUT_S
    assert not seen["kwargs"].get("shell")


@pytest.mark.parametrize("failure", [
    SimpleNamespace(returncode=1),
    subprocess.TimeoutExpired("systemctl", 10),
    OSError("boom"),
])
def test_systemd_failure_is_logged_not_raised(monkeypatch, caplog, failure):
    def run(argv, **kwargs):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(supervisor, "shutil", SimpleNamespace(which=lambda name: "/usr/bin/systemctl"))
    monkeypatch.setattr(supervisor, "subprocess", fake_subprocess(run))
    assert supervisor.restart("systemd") is False
    assert "restart:" in caplog.text


def test_missing_systemctl_is_logged(monkeypatch, caplog):
    monkeypatch.setattr(supervisor, "shutil", SimpleNamespace(which=lambda name: None))
    assert supervisor.restart("systemd") is False
    assert "systemctl not found" in caplog.text


def test_docker_restart_signals_itself(monkeypatch):
    sent = []
    fake_os = SimpleNamespace(kill=lambda pid, sig: sent.append((pid, sig)), getpid=lambda: 4242)
    monkeypatch.setattr(supervisor, "os", fake_os)
    assert supervisor.restart("docker") is True
    assert sent == [(4242, signal.SIGTERM)]
