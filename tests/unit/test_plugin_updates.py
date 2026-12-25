"""Las versiones del plugin Fogar y su instalación (`services/plugin_updates.py`), contra un GitHub
falso (`httpx.MockTransport`) y un subproceso falso: nunca se ejecuta OpenClaw de verdad."""

import asyncio
import hashlib
import io
import json
import tarfile
from pathlib import Path

import httpx
import pytest

from fogar_gateway.services import plugin_updates as pu
from fogar_gateway.services.plugin_updates import PluginUpdateError, PluginUpdates

PACKAGE = b"el paquete del plugin"
# Lo que escribe OpenClaw 2026.12.18 sin terminal: dice que falta el permiso, no cuál.
CONSENT_TEXT = ('WARNING - Installing plugin from local npm-pack archive\n'
                'Plugin "fogar" requires capability consent. The plugin was not updated. Re-run …\n')


def package(tools: list[str], **manifest) -> bytes:
    """Un tgz de npm con el manifiesto del plugin."""
    raw = json.dumps({"id": "fogar", "contracts": {"tools": tools}, **manifest}).encode()
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        info = tarfile.TarInfo("package/openclaw.plugin.json")
        info.size = len(raw)
        tar.addfile(info, io.BytesIO(raw))
    return out.getvalue()
DL = "https://github.com/fogarhome/fogar-openclaw/releases/download"


def release(version: str, **extra) -> dict:
    name = pu.package_name(version)
    return {
        "tag_name": f"v{version}",
        "draft": False,
        "prerelease": False,
        "published_at": "2026-12-06T10:00:00Z",
        "body": f"notas de {version}",
        "assets": [
            {"name": name, "browser_download_url": f"{DL}/v{version}/{name}"},
            {"name": "SHA256SUMS", "browser_download_url": f"{DL}/v{version}/SHA256SUMS"},
        ],
        **extra,
    }


class FakeGitHub:
    """La API y las descargas. `down` = GitHub caído; `sums` = lo que dice SHA256SUMS."""

    def __init__(self) -> None:
        self.releases = [release("0.2.1"), release("0.3.0")]
        self.package = PACKAGE
        self.sums: bytes | None = None
        self.down = False
        self.seen: list[str] = []
        self.redirect_to: str | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.seen.append(url)
        if self.down:
            raise httpx.ConnectError("caído", request=request)
        if request.url.host == "api.github.com":
            return httpx.Response(200, json=self.releases)
        if url.endswith("/SHA256SUMS"):
            version = url.split("/")[-2].removeprefix("v")
            digest = hashlib.sha256(self.package).hexdigest()
            sums = self.sums if self.sums is not None else f"{digest}  {pu.package_name(version)}\n".encode()
            return httpx.Response(200, content=sums)
        if request.url.host == "github.com" and url.endswith(".tgz"):
            # Como GitHub: la descarga redirige a su almacén.
            target = self.redirect_to or "https://release-assets.githubusercontent.com/x.tgz"
            return httpx.Response(302, headers={"location": target})
        if request.url.host.endswith(".githubusercontent.com"):
            return httpx.Response(200, content=self.package)
        return httpx.Response(404)


class FakeRun:
    def __init__(self, code: int | None = 0) -> None:
        self.code = code
        self.output = ""
        self.needs_consent = False  # OpenClaw pide aceptar las capacidades del paquete
        self.argv: list[list[str]] = []
        self.files: list[bytes] = []
        self.gate: asyncio.Event | None = None

    async def __call__(self, argv: list[str], timeout: float) -> tuple[int | None, str]:
        self.argv.append(argv)
        path = Path(argv[3].removeprefix("npm-pack:"))
        self.files.append(path.read_bytes())  # lo que vería OpenClaw
        if self.gate is not None:
            await self.gate.wait()
        if self.needs_consent and "--accept-capabilities" not in argv:
            return 1, CONSENT_TEXT
        return self.code, self.output


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


async def no_sleep(_: float) -> None:
    return None


@pytest.fixture
def gh():
    return FakeGitHub()


@pytest.fixture
def env(gh):
    state = {"installed": "0.2.1", "hello": "0.3.0"}
    run = FakeRun()
    clock = Clock()

    async def hello() -> str | None:
        return state["hello"]

    updates = PluginUpdates(
        lambda: state["installed"], hello,
        transport=httpx.MockTransport(gh.handler),
        command=lambda: (["/usr/bin/openclaw"], None),
        run=run, clock=clock, sleep=no_sleep, tools=lambda: {"tv_state", "ui_show"},
    )
    return updates, run, clock, state


async def finished(updates: PluginUpdates) -> dict:
    assert updates._task is not None
    await updates._task
    job = updates.summary()["job"]
    assert job is not None
    return job


async def ok_audit() -> None:
    return None


# --- la lista ----------------------------------------------------------------------------


async def test_overview_lists_official_versions_newest_first(env, gh):
    updates, _, _, _ = env
    gh.releases += [
        release("9.0.0", draft=True),
        release("8.0.0", prerelease=True),
        {**release("7.0.0"), "tag_name": "v7.0.0-rc.1"},
        {**release("6.0.0"), "assets": [release("6.0.0")["assets"][0]]},  # sin SHA256SUMS
        {**release("5.0.0"), "assets": [  # un fichero fuera de las releases del repo
            {"name": pu.package_name("5.0.0"), "browser_download_url": "https://evil.example/x.tgz"},
            release("5.0.0")["assets"][1],
        ]},
        "basura",
    ]
    body = await updates.overview()
    assert body["installed"] == "0.2.1"
    assert body["latest"] == "0.3.0"
    assert [v["version"] for v in body["available"]] == ["0.3.0", "0.2.1"]
    assert body["available"][0] == {
        "version": "0.3.0", "published_at": "2026-12-06T10:00:00Z", "notes": "notas de 0.3.0",
    }
    assert body["can_install"] is True and "reason" not in body
    assert body["checked_at"] is not None and "warning" not in body
    assert body["job"] is None


@pytest.mark.parametrize("url", [
    f"{DL}/v4.0.0/../../../evil/repo/releases/download/v4.0.0/{pu.package_name('4.0.0')}",
    f"{DL}/v3.9.0/{pu.package_name('4.0.0')}",  # el paquete de otra release
    f"{DL}/v4.0.0/{pu.package_name('4.0.0')}?x=1",
    f"{DL}/v4.0.0/sub/{pu.package_name('4.0.0')}",
])
def test_only_the_exact_release_url_is_official(url):
    raw = release("4.0.0")
    raw["assets"][0]["browser_download_url"] = url
    assert pu.parse_releases([raw]) == []
    assert [r.version for r in pu.parse_releases([release("4.0.0")])] == ["4.0.0"]
    bare = {**release("4.0.0"), "tag_name": "4.0.0"}  # un tag sin `v`: su URL, tal cual
    for asset in bare["assets"]:
        asset["browser_download_url"] = asset["browser_download_url"].replace("/v4.0.0/", "/4.0.0/")
    assert [r.version for r in pu.parse_releases([bare])] == ["4.0.0"]


async def test_the_list_is_cached_six_hours(env, gh):
    updates, _, clock, _ = env
    await updates.overview()
    clock.t += pu.CACHE_S - 1
    await updates.overview()
    assert len(gh.seen) == 1
    clock.t += 1
    await updates.overview()
    assert len(gh.seen) == 2


async def test_check_now_at_most_once_a_minute(env, gh):
    updates, _, clock, _ = env
    await updates.overview(force=True)
    await updates.overview(force=True)
    assert len(gh.seen) == 1
    clock.t += pu.CHECK_MIN_S
    await updates.overview(force=True)
    assert len(gh.seen) == 2


async def test_github_down_keeps_the_cache_with_a_warning(env, gh):
    updates, _, clock, _ = env
    first = await updates.overview()
    gh.down = True
    clock.t += pu.CACHE_S
    body = await updates.overview()
    assert body["warning"] == "github_unavailable"
    assert body["latest"] == "0.3.0" and body["checked_at"] == first["checked_at"]
    # Tras el fallo no se pregunta en cada GET.
    await updates.overview()
    assert len(gh.seen) == 2
    gh.down = False
    clock.t += pu.CHECK_MIN_S
    assert "warning" not in await updates.overview()


async def test_github_down_without_cache(env, gh):
    updates, _, _, _ = env
    gh.down = True
    body = await updates.overview()
    assert body["warning"] == "github_unavailable"
    assert body["available"] == [] and body["latest"] is None and body["checked_at"] is None


async def test_github_that_hangs_times_out(env, monkeypatch):
    updates, _, _, _ = env
    monkeypatch.setattr(pu, "TIMEOUT_S", 0.05)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200, json=[])

    updates._transport = httpx.MockTransport(slow)
    body = await asyncio.wait_for(updates.overview(), 2)
    assert body["warning"] == "github_unavailable"


async def test_a_list_that_is_not_json(env, gh):
    updates, _, _, _ = env
    gh.releases = {"message": "rate limited"}  # type: ignore[assignment]
    assert (await updates.overview())["warning"] == "github_unavailable"


async def test_cannot_install_reason_in_overview(env):
    updates, _, _, _ = env
    updates._command = lambda: (None, "remote_orchestrator")
    body = await updates.overview()
    assert body["can_install"] is False and body["reason"] == "remote_orchestrator"


# --- instalar ----------------------------------------------------------------------------


async def test_install_downloads_checks_installs_and_says_hello(env, gh):
    updates, run, _, _ = env
    job = await updates.install("0.3.0", ok_audit)
    assert job["status"] == "installing" and job["version"] == "0.3.0"
    done = await finished(updates)
    assert done["status"] == "done" and "reason" not in done and done["finished_at"]
    [argv] = run.argv
    assert argv[:3] == ["/usr/bin/openclaw", "plugins", "install"]
    assert argv[3].startswith("npm-pack:") and argv[3].endswith(pu.package_name("0.3.0"))
    assert argv[4] == "--force"
    assert run.files == [PACKAGE]
    assert not Path(argv[3].removeprefix("npm-pack:")).parent.exists()  # el temporal se borra
    assert any("githubusercontent.com" in u for u in gh.seen)  # siguió la redirección


async def test_checksum_mismatch_installs_nothing(env, gh):
    updates, run, _, _ = env
    gh.sums = f"{'0' * 64}  {pu.package_name('0.3.0')}\n".encode()
    await updates.install("0.3.0", ok_audit)
    job = await finished(updates)
    assert job == {**job, "status": "failed", "reason": "checksum_mismatch"}
    assert run.argv == []


async def test_sums_without_the_package_line_is_a_mismatch(env, gh):
    updates, run, _, _ = env
    gh.sums = b"abc  otro.tgz\n"
    await updates.install("0.3.0", ok_audit)
    assert (await finished(updates))["reason"] == "checksum_mismatch"
    assert run.argv == []


@pytest.mark.parametrize("version", [
    "9.9.9",  # no está en la lista
    "https://evil.example/plugin.tgz",
    "/tmp/plugin.tgz",
    "npm-pack:/tmp/x.tgz",
    "0.3.0 --force",
    "v0.3.0",
    None,
    3,
])
async def test_unknown_version_downloads_nothing(env, gh, version):
    updates, run, _, _ = env
    audited: list[int] = []

    async def audit() -> None:
        audited.append(1)

    with pytest.raises(PluginUpdateError) as e:
        await updates.install(version, audit)
    assert e.value.code == "unknown_version"
    assert not any("releases/download" in u or "githubusercontent" in u for u in gh.seen)
    assert run.argv == [] and audited == [] and updates.summary()["job"] is None


async def test_a_url_never_reaches_github(env, gh):
    updates, _, _, _ = env
    with pytest.raises(PluginUpdateError):
        await updates.install("https://github.com/x.tgz", ok_audit)
    assert gh.seen == []


async def test_redirect_outside_github_is_refused(env, gh):
    updates, run, _, _ = env
    gh.redirect_to = "https://evil.example/x.tgz"
    await updates.install("0.3.0", ok_audit)
    assert (await finished(updates))["reason"] == "download_failed"
    assert run.argv == [] and not any("evil" in u for u in gh.seen)


async def test_too_large_package(env, gh, monkeypatch):
    updates, run, _, _ = env
    monkeypatch.setattr(pu, "MAX_BYTES", 10)
    await updates.install("0.3.0", ok_audit)
    assert (await finished(updates))["reason"] == "too_large"
    assert run.argv == []


async def test_one_install_at_a_time(env):
    updates, run, _, _ = env
    run.gate = asyncio.Event()
    await updates.install("0.3.0", ok_audit)
    with pytest.raises(PluginUpdateError) as e:
        await updates.install("0.2.1", ok_audit)
    assert e.value.code == "install_in_progress"
    run.gate.set()
    assert (await finished(updates))["status"] == "done"
    await updates.install("0.3.0", ok_audit)  # acabado el primero, se puede otra vez
    await finished(updates)


async def test_cannot_install_without_command(env):
    updates, run, _, _ = env
    updates._command = lambda: (None, "openclaw_not_found")
    with pytest.raises(PluginUpdateError) as e:
        await updates.install("0.3.0", ok_audit)
    assert e.value.code == "cannot_install" and run.argv == []


async def test_audit_failure_starts_nothing(env):
    updates, run, _, _ = env

    async def broken() -> None:
        raise RuntimeError("sin auditoría")

    with pytest.raises(RuntimeError):
        await updates.install("0.3.0", broken)
    assert updates.summary()["job"] is None and updates._task is None and run.argv == []


async def test_audit_runs_before_anything_is_downloaded(env, gh):
    updates, _, _, _ = env
    seen_at_audit: list[int] = []

    async def audit() -> None:
        seen_at_audit.append(sum("releases/download" in u for u in gh.seen))

    await updates.install("0.3.0", audit)
    await finished(updates)
    assert seen_at_audit == [0]


@pytest.mark.parametrize(("code", "reason"), [(1, "install_failed"), (None, "install_timeout")])
async def test_openclaw_fails(env, code, reason):
    updates, run, _, _ = env
    run.code = code
    await updates.install("0.3.0", ok_audit)
    assert (await finished(updates))["reason"] == reason


async def test_not_applied_when_hello_says_another_version(env):
    updates, _, _, state = env
    state["hello"] = "0.2.1"  # OpenClaw guardó la instalación pero no recargó el plugin
    await updates.install("0.3.0", ok_audit)
    assert (await finished(updates))["reason"] == "not_applied"


async def test_hello_is_retried_until_the_new_version_answers(gh):
    answers = iter([None, "0.2.1", "0.3.0"])

    async def hello() -> str | None:
        return next(answers)

    updates = PluginUpdates(
        lambda: "0.2.1", hello, transport=httpx.MockTransport(gh.handler),
        command=lambda: (["/x/openclaw"], None), run=FakeRun(), sleep=no_sleep,
    )
    await updates.install("0.3.0", ok_audit)
    assert (await finished(updates))["status"] == "done"


async def test_hello_waits_about_90_s_for_openclaw_to_reload(gh):
    """OpenClaw puede tardar ~60 s en recargar el plugin: se sigue preguntando ~90 s y se para en
    cuanto contesta la versión nueva."""
    answers = iter(["0.2.1"] * 10 + ["0.3.0"])
    slept: list[float] = []

    async def hello() -> str | None:
        return next(answers)

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    updates = PluginUpdates(
        lambda: "0.2.1", hello, transport=httpx.MockTransport(gh.handler),
        command=lambda: (["/x/openclaw"], None), run=FakeRun(), sleep=sleep,
    )
    await updates.install("0.3.0", ok_audit)
    assert (await finished(updates))["status"] == "done"
    assert slept == [pu.HELLO_RETRY_S] * 10
    assert pu.HELLO_TRIES * pu.HELLO_RETRY_S >= 90


async def test_refresh_loop_survives_an_unexpected_error(env, monkeypatch):
    """Un fallo inesperado de una comprobación se registra y el bucle sigue con la siguiente."""
    updates, _, _, _ = env
    tries: list[int] = []

    async def boom(force: bool) -> None:
        tries.append(1)
        raise RuntimeError("inesperado")

    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 3:
            raise asyncio.CancelledError  # el apagado

    monkeypatch.setattr(updates, "_refresh", boom)
    monkeypatch.setattr(updates, "_sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await updates.refresh_loop()
    assert len(tries) == 2
    assert slept == [pu.FIRST_CHECK_S, pu.CACHE_S, pu.CACHE_S]


async def test_an_invalid_url_is_a_failed_download(env, gh, monkeypatch):
    """`httpx.InvalidURL` no es un `HTTPError`: sin tratarla, la instalación acababa en
    `internal_error`."""
    updates, run, _, _ = env
    await updates.overview()

    async def bad(*_args, **_kwargs) -> bytes:
        raise httpx.InvalidURL("mal")

    monkeypatch.setattr(updates, "_get", bad)
    await updates.install("0.3.0", ok_audit)
    assert (await finished(updates))["reason"] == "download_failed"
    assert run.argv == []


async def test_summary_has_no_network(env, gh):
    updates, _, _, _ = env
    assert updates.summary() == {"latest": None, "job": None}
    assert gh.seen == []
    await updates.overview()
    assert updates.summary()["latest"] == "0.3.0"


# --- piezas sueltas ----------------------------------------------------------------------


def test_expected_sha256():
    digest = "a" * 64
    assert pu.expected_sha256(f"{digest}  f.tgz\n".encode(), "f.tgz") == digest
    assert pu.expected_sha256(f"{digest} *f.tgz\n".encode(), "f.tgz") == digest
    assert pu.expected_sha256(f"{'A' * 64}  f.tgz".encode(), "f.tgz") == digest
    assert pu.expected_sha256(b"xyz  f.tgz", "f.tgz") is None
    assert pu.expected_sha256(f"{digest}  g.tgz".encode(), "f.tgz") is None


@pytest.mark.parametrize(("url", "api", "ok"), [
    ("https://github.com/a", False, True),
    ("https://objects.githubusercontent.com/a", False, True),
    ("https://release-assets.githubusercontent.com/a", False, True),
    ("http://github.com/a", False, False),
    ("https://github.com.evil.example/a", False, False),
    ("https://evilgithubusercontent.com/a", False, False),
    ("https://user@github.com/a", False, False),
    ("https://github.com:8443/a", False, False),
    ("https://api.github.com/a", False, False),
    ("https://api.github.com/a", True, True),
    ("https://github.com/a", True, False),
])
def test_trusted_hosts(url, api, ok):
    assert pu._trusted(url, api=api) is ok


def test_openclaw_command(tmp_path, monkeypatch):
    remote = pu.openclaw_command("openclaw.tailnet.ts.net", "")
    assert remote == (None, "remote_orchestrator")
    exe = tmp_path / "openclaw"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    assert pu.openclaw_command("127.0.0.1", str(exe)) == ([str(exe)], None)
    assert pu.openclaw_command("::1", "relativo/openclaw") == (None, "openclaw_not_found")
    assert pu.openclaw_command("localhost", str(tmp_path / "no")) == (None, "openclaw_not_found")
    # Vacío: el del PATH; si no, node + el launcher de ~/.openclaw.
    monkeypatch.setattr(pu.shutil, "which", lambda n: "/usr/bin/openclaw" if n == "openclaw" else None)
    assert pu.openclaw_command("127.0.0.1", "", tmp_path) == (["/usr/bin/openclaw"], None)
    monkeypatch.setattr(pu.shutil, "which", lambda n: "/usr/bin/node" if n == "node" else None)
    assert pu.openclaw_command("127.0.0.1", "", tmp_path) == (None, "openclaw_not_found")
    launcher = tmp_path / pu.LAUNCHER
    launcher.parent.mkdir(parents=True)
    launcher.write_text("")
    assert pu.openclaw_command("[::1]", "", tmp_path) == (["/usr/bin/node", str(launcher)], None)


async def test_run_command_does_not_pass_the_gateway_secrets(monkeypatch):
    """OpenClaw solo recibe `CHILD_ENV`: ni el token de administración ni el de OpenClaw."""
    monkeypatch.setenv("ADMIN_TOKEN", "secreto-admin")
    monkeypatch.setenv("OPENCLAW_TOKEN", "secreto-openclaw")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", "/home/fogar")
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    seen: dict = {}

    class Proc:
        pid = 0
        returncode = 0

        async def wait(self) -> int:
            return 0

    async def fake_exec(*argv, **kwargs):
        seen.update(kwargs)
        return Proc()

    monkeypatch.setattr(pu.asyncio, "create_subprocess_exec", fake_exec)
    assert await pu.run_command(["/x/openclaw", "plugins"], 5) == (0, "")
    env = seen.get("env")
    assert env is not None, "sin env, el subproceso hereda todo el entorno del gateway"
    assert "ADMIN_TOKEN" not in env and "OPENCLAW_TOKEN" not in env
    assert env["PATH"] == "/usr/bin:/bin" and env["HOME"] == "/home/fogar"
    assert "XDG_RUNTIME_DIR" not in env
    assert set(env) <= set(pu.CHILD_ENV)


async def test_run_command_real_subprocess_and_timeout(tmp_path):
    """El ejecutor de verdad con `true`/`sleep` (nunca OpenClaw): código y plazo."""
    assert await pu.run_command(["true"], 5) == (0, "")
    assert await pu.run_command(["false"], 5) == (1, "")
    assert await pu.run_command(["sh", "-c", "echo uno; echo dos >&2; exit 3"], 5) == (3, "uno\ndos\n")
    assert (await pu.run_command(["sleep", "10"], 0.1))[0] is None


# --- las capacidades nuevas ----------------------------------------------------------------


async def test_new_capabilities_are_shown_not_accepted(env, gh):
    """OpenClaw pide aceptar capacidades: el trabajo dice cuáles y no se aceptan solas."""
    updates, run, _, _ = env
    run.needs_consent = True
    gh.package = package(["tv_state", "ha_search", "ha_act"], hooks=["before_tool_call"])
    await updates.install("0.3.0", ok_audit)
    job = await finished(updates)
    assert job["status"] == "failed" and job["reason"] == "consent_required"
    assert job["consent"] == {"tools": ["ha_act", "ha_search"], "other": ["hooks"]}
    assert "--accept-capabilities" not in run.argv[0]


async def test_accepting_what_was_shown_installs(env, gh):
    updates, run, _, _ = env
    run.needs_consent = True
    gh.package = package(["tv_state", "ha_act"])
    await updates.install("0.3.0", ok_audit)
    await finished(updates)
    await updates.install("0.3.0", ok_audit, accept_capabilities=True)
    job = await finished(updates)
    assert job["status"] == "done" and "consent" not in job
    assert run.argv[1][4:] == ["--force", "--accept-capabilities"]


async def test_accepting_what_was_never_shown_shows_it_first(env, gh):
    """El permiso vale para el paquete que se enseñó: sin enseñarlo, o si cambió, se enseña."""
    updates, run, _, _ = env
    run.needs_consent = True
    gh.package = package(["tv_state", "ha_act"])
    await updates.install("0.3.0", ok_audit, accept_capabilities=True)
    assert (await finished(updates))["reason"] == "consent_required"
    gh.package = package(["tv_state", "ha_act", "shell"])  # otro paquete con la misma versión
    await updates.install("0.3.0", ok_audit, accept_capabilities=True)
    job = await finished(updates)
    assert job["reason"] == "consent_required" and job["consent"]["tools"] == ["ha_act", "shell"]
    assert all("--accept-capabilities" not in argv for argv in run.argv)


async def test_consent_with_an_unreadable_package_cannot_be_accepted(env):
    updates, run, _, _ = env
    run.needs_consent = True  # PACKAGE no es un tgz: no hay nada que enseñar
    for _ in range(2):
        await updates.install("0.3.0", ok_audit, accept_capabilities=True)
        job = await finished(updates)
        assert job["reason"] == "install_failed" and "consent" not in job
    assert all("--accept-capabilities" not in argv for argv in run.argv)


@pytest.mark.parametrize("manifest", [
    {"contracts": []}, {"contracts": {"tools": "ha_act"}}, {"contracts": {"tools": [{"a": 1}]}},
])
def test_package_surface_with_odd_shapes(manifest):
    surface = pu.package_surface(package([], **manifest), set())
    assert surface is None or surface["other"] or surface["tools"]  # nunca «nada nuevo» de algo que no se entiende
