"""
logs.py
~~~~~~~
`fogar-gw logs`: lee el journal del servicio de usuario. journald da la misma prioridad a todo
lo que sale por stdout, así que el nivel y la sesión se filtran aquí, en los dos formatos de
`core/logging.py` (JSON y texto). `subprocess` se importa dentro de la función (`--help` < 150 ms).
"""

import json
import os
import re
import shutil
from collections.abc import Iterable, Iterator

import click

from fogar_gateway.cli import service
from fogar_gateway.cli.api import ApiError

LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
# Las líneas de uvicorn en formato texto: `INFO:     127.0.0.1:1234 - "GET / HTTP/1.1" 200`.
_UVICORN = re.compile(rf"({'|'.join(LEVELS)}):\s")


def _level_of(line: str) -> str | None:
    """Nivel de la línea (JSON `level`, 3.er campo de `ts | logger | LEVEL | msg` o prefijo
    `LEVEL:` de uvicorn), si lo hay."""
    if line.startswith("{"):
        try:
            data = json.loads(line)
        except ValueError:
            return None
        return str(data["level"]) if isinstance(data, dict) and "level" in data else None
    parts = line.split(" | ", 3)
    if len(parts) == 4 and parts[2] in LEVELS:
        return parts[2]
    m = _UVICORN.match(line)
    return m.group(1) if m else None


# Las líneas de un traceback de logging.exception: heredan el veredicto de su cabecera.
_TB_START = ("Traceback (most recent call last):",
             "During handling of the above exception, another exception occurred:",
             "The above exception was the direct cause of the following exception:")
_EXC_LINE = re.compile(r"[A-Za-z_][\w.]*(:|$)")  # la última: `ValueError: roto`


def filter_lines(lines: Iterable[str], min_level: str | None, session: str | None) -> Iterator[str]:
    """Las líneas (con su salto) que pasan los filtros. Un traceback sigue la suerte de su cabecera;
    cualquier otra línea sin nivel (`Fatal Python error`, prints, warnings) se juzga sola."""
    keep: bool | None = None  # veredicto del bloque en curso; None: aún no hay cabecera
    in_tb = False
    for line in lines:
        text = line.rstrip("\n")
        if text.startswith("{") or _level_of(text) is not None:
            keep, in_tb = matches(text, min_level, session), False
            ok = keep
        # Una línea en blanco hereda siempre: separa los tracebacks encadenados tras `Error: …`.
        elif text in _TB_START or text.startswith((" ", "\t")) or not text:
            in_tb = in_tb or text in _TB_START
            ok = matches(text, min_level, session) if keep is None else keep
        elif in_tb and _EXC_LINE.match(text):
            in_tb = False
            ok = matches(text, min_level, session) if keep is None else keep
        else:
            keep, in_tb = matches(text, min_level, session), False
            ok = keep
        if ok:
            yield line


def matches(line: str, min_level: str | None, session: str | None) -> bool:
    """Si la línea pasa los filtros. Lo que no se entiende pasa sin filtrar."""
    if min_level is not None:
        level = _level_of(line)
        if level in LEVELS and LEVELS.index(level) < LEVELS.index(min_level.upper()):
            return False
    if session is not None:
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                return True
            if isinstance(data, dict):
                # F-r6-1: los avisos del bridge solo llevan «[client_id] …» en el mensaje.
                return session in (data.get("session_id"), data.get("client_id")) or session in str(
                    data.get("msg", "")
                )
            return True
        return session in line
    return True


@click.command()
@click.option("--follow", "-f", is_flag=True, help="Sigue los registros nuevos.")
@click.option("--lines", "-n", type=click.IntRange(min=0), default=100, show_default=True,
              help="Líneas del final a mostrar.")
@click.option("--level", type=click.Choice(LEVELS, case_sensitive=False),
              help="Nivel mínimo.")
@click.option("--session", metavar="ID", help="Solo esta sesión o cliente.")
def logs(follow: bool, lines: int, level: str | None, session: str | None) -> None:
    """Registros del servicio."""
    service.require_unit()
    if shutil.which("journalctl") is None:
        raise ApiError(service.NO_SERVICE_MSG, 1)
    cmd = ["journalctl", "--user", "-u", service.UNIT_NAME, "-o", "cat", "-n", str(lines)]
    if follow:
        cmd.append("-f")
    if level is None and session is None:
        os.execvp("journalctl", cmd)
        return
    import subprocess

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, encoding="utf-8",
                            errors="replace")  # un byte no UTF-8 no corta el stream
    try:
        assert proc.stdout is not None
        for line in filter_lines(proc.stdout, level, session):
            click.echo(line, nl=False)
        code = proc.wait()
    except KeyboardInterrupt:
        return  # Ctrl+C es la forma normal de dejar `-f`: sin traceback, salida 0
    finally:
        proc.terminate()
        proc.wait()
    if code:
        raise ApiError(f"journalctl falló (código {code}).", 1)
