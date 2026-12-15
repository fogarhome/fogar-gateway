"""Asking the process supervisor to restart the gateway (the dashboard's «Restart now»).

The gateway never restarts itself: it asks whoever supervises it and that one starts it again
with the new config.env. Two supervisors are known:

- systemd: the user unit `fogar-gateway.service` that `fogar-gw install` writes
  (`Restart=on-failure`). Detected by `INVOCATION_ID` (set by systemd for every unit) plus this
  process living in that unit's cgroup, so a gateway started by hand from a shell of a
  systemd-managed session never restarts some other unit. `systemctl --user --no-block restart`.
- Docker: `/.dockerenv`; SIGTERM to ourselves and compose's `restart: unless-stopped` starts the
  container again (any exit code).

Neither (a hand-started `serve`/uvicorn): `detect()` is None and the route answers 409.
"""

import logging
import os
import shutil
import signal
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Final, Literal

from fogar_gateway.access import in_docker

logger = logging.getLogger(__name__)

UNIT: Final = "fogar-gateway.service"  # the same name `cli/service.py` installs
SYSTEMCTL_TIMEOUT_S: Final = 10.0
CGROUP_FILE: Final = Path("/proc/self/cgroup")

Supervisor = Literal["systemd", "docker"]


def _in_own_unit(cgroup_file: Path) -> bool:
    """Does this process live in `fogar-gateway.service`? The last cgroup path segment says so."""
    try:
        lines = cgroup_file.read_text().splitlines()
    except OSError:
        return False
    return any(line.rsplit("/", 1)[-1] == UNIT for line in lines)


def detect(
    environ: Mapping[str, str] | None = None,
    cgroup_file: Path = CGROUP_FILE,
    dockerenv: str = "/.dockerenv",
) -> Supervisor | None:
    """Who would start this process again, or None when nobody is known to."""
    env = os.environ if environ is None else environ
    if env.get("INVOCATION_ID") and _in_own_unit(cgroup_file) and shutil.which("systemctl"):
        return "systemd"  # without systemctl a restart could not even be asked for
    if in_docker(dockerenv):
        return "docker"
    return None


def restart(kind: Supervisor) -> bool:
    """Ask the supervisor to restart us; True if the request went out. Blocking (run it in a
    thread). Never raises: a failure is logged by type and exit code, never by command output."""
    if kind == "docker":
        os.kill(os.getpid(), signal.SIGTERM)
        return True
    systemctl = shutil.which("systemctl")
    if systemctl is None:
        logger.error("restart: systemctl not found")
        return False
    argv = [systemctl, "--user", "--no-block", "restart", UNIT]
    try:  # fixed argv, never a shell
        done = subprocess.run(argv, capture_output=True, timeout=SYSTEMCTL_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.error("restart: systemctl failed (%s)", type(e).__name__)
        return False
    if done.returncode != 0:
        logger.error("restart: systemctl exited with %d", done.returncode)
        return False
    return True
