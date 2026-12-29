"""install.sh comprueba lo que descarga de la release (el wheel y constraints.txt) contra su
SHA256SUMS antes de instalar, y uv instala exactamente la copia comprobada. Órdenes falsas: nada
sale a la red ni se instala de verdad."""

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SHELL = shutil.which("dash") or shutil.which("sh")
VERSION = "1.2.3"
WHEEL = f"fogar_gateway-{VERSION}-py3-none-any.whl"

_FAKES = {
    "uname": 'case "$1" in -s) echo Linux ;; -m) echo x86_64 ;; *) echo Linux ;; esac',
    "id": 'case "$1" in -u) echo 1000 ;; -un) echo prueba ;; *) echo 1000 ;; esac',
    "systemctl": "exit 0",
    "loginctl": "echo yes",
    "git": "exit 0",
    "sudo": 'echo "sudo $*" >> "$LOG"; exit 1',
    # curl -fsSL [--proto …] -o DEST URL: copia el asset falso que se llame como el final de la URL.
    "curl": 'echo "curl $*" >> "$LOG"\n'
            'out=; for a; do [ "$prev" = -o ] && out=$a; prev=$a; done\n'
            'src="$ASSETS/${a##*/}"; [ -n "$out" ] && [ -f "$src" ] || exit 22\n'
            'cp "$src" "$out"',
    "fogar-gw": "exit 0",
    "uv": 'echo "uv $*" >> "$LOG"\n'
          'if [ "$1 $2" = "tool dir" ]; then echo "$FAKEBIN"; fi\nexit 0',
}


def _assets(tmp_path: Path, sums: bool = True, tamper: str | None = None,
            edit=None) -> Path:
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / WHEEL).write_bytes(b"wheel falso")
    (assets / "constraints.txt").write_text("alembic==1.20.1 --hash=sha256:" + "0" * 64 + "\n")
    lines = [f"{hashlib.sha256((assets / n).read_bytes()).hexdigest()}  {n}"
             for n in (WHEEL, "constraints.txt")]
    if edit:
        lines = edit(lines)
    if sums:
        (assets / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    if tamper:
        (assets / tamper).write_bytes(b"otra cosa")
    return assets


def _run(tmp_path: Path, assets: Path, **extra: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    for name, body in _FAKES.items():
        p = fakebin / name
        p.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        p.chmod(0o755)
    log = tmp_path / "log.txt"
    log.write_text("", encoding="utf-8")
    (tmp_path / "home").mkdir()
    env = {"PATH": f"{fakebin}:/usr/bin:/bin", "HOME": str(tmp_path / "home"),
           "XDG_CONFIG_HOME": str(tmp_path / "cfg"), "FOGAR_VERSION": VERSION, "LANG": "C",
           "LOG": str(log), "FAKEBIN": str(fakebin), "ASSETS": str(assets),
           "TMPDIR": str(tmp_path), **extra}
    assert SHELL is not None
    r = subprocess.run([SHELL, str(REPO / "install.sh"), "--no-onboard"], env=env,
                       capture_output=True, text=True, timeout=30, check=False,
                       stdin=subprocess.DEVNULL)
    return r, log.read_text(encoding="utf-8").splitlines()


@pytest.mark.skipif(SHELL is None, reason="no hay sh")
def test_install_uses_the_checked_wheel_and_constraints(tmp_path):
    r, calls = _run(tmp_path, _assets(tmp_path))
    assert r.returncode == 0, (r.stdout, r.stderr)
    [install] = [c for c in calls if c.startswith("uv tool install")]
    assert "releases/download" not in install, install  # nada por URL: lo descargado y comprobado
    assert f"/{WHEEL}" in install and "/constraints.txt" in install
    assert any("SHA256SUMS" in c for c in calls if c.startswith("curl"))


@pytest.mark.skipif(SHELL is None, reason="no hay sh")
@pytest.mark.parametrize("tamper", [WHEEL, "constraints.txt"])
def test_a_changed_asset_is_not_installed(tmp_path, tamper):
    r, calls = _run(tmp_path, _assets(tmp_path, tamper=tamper))
    assert r.returncode != 0
    assert not [c for c in calls if c.startswith("uv tool install")]


@pytest.mark.skipif(SHELL is None, reason="no hay sh")
def test_without_sha256sums_nothing_is_installed(tmp_path):
    r, calls = _run(tmp_path, _assets(tmp_path, sums=False))
    assert r.returncode != 0
    assert not [c for c in calls if c.startswith("uv tool install")]


@pytest.mark.skipif(SHELL is None, reason="no hay sh")
@pytest.mark.parametrize("edit", [
    lambda ls: [ls[0], ls[0]],                                  # el wheel dos veces, constraints sin línea
    lambda ls: [ls[0], ls[1].upper()],                          # la de constraints no es un hash válido
    lambda ls: [ls[0], ls[1][1:]],                              # 63 caracteres
    lambda ls: [ls[0].replace(".whl", "Xwhl"), ls[1]],         # el punto no es un comodín
], ids=["wheel-twice", "upper", "short", "dot"])
def test_each_asset_needs_exactly_one_valid_line(tmp_path, edit):
    r, calls = _run(tmp_path, _assets(tmp_path, edit=edit))
    assert r.returncode != 0
    assert not [c for c in calls if c.startswith("uv tool install")]


@pytest.mark.skipif(SHELL is None, reason="no hay sh")
def test_a_source_that_is_not_a_directory_does_not_replace_the_checked_wheel(tmp_path):
    r, calls = _run(tmp_path, _assets(tmp_path), FOGAR_SOURCE="otro-paquete @ https://x/y.whl")
    assert r.returncode == 0, (r.stdout, r.stderr)
    [install] = [c for c in calls if c.startswith("uv tool install")]
    assert "otro-paquete" not in install and f"/{WHEEL}" in install
