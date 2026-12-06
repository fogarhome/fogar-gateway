"""Las herramientas de los aparatos para el agente (#480) en `status` y `doctor`: el bloque
`tools` de `/system/state`, dicho en una sola frase. Solo stdlib (la CLI arranca en < 150 ms)."""

from typing import Any


def version_key(version: str) -> tuple[int, ...]:
    """`X.Y.Z` como tupla para comparar; ValueError si no es una versión. También la usa el
    gateway (`services/plugin_updates.py`)."""
    return tuple(map(int, version.split(".")))


def newer(latest: Any, installed: Any) -> bool:
    """¿Es `latest` (X.Y.Z) posterior a `installed`? False si alguna no es una versión."""
    try:
        return version_key(str(latest)) > version_key(str(installed))
    except ValueError:
        return False


def _update_note(block: dict[str, Any]) -> str:
    """La instalación en curso o la versión nueva publicada (`latest`, `job`); "" si nada."""
    job = block.get("job")
    if isinstance(job, dict) and job.get("status") == "installing":
        return f" · instalando el plugin {job.get('version')}"
    latest = block.get("latest")
    if newer(latest, block.get("version")):
        return f" · hay plugin {latest} · fogar-gw plugin update"
    return ""


def describe(block: Any) -> tuple[str, str] | None:
    """`(nivel, texto)` del bloque; None si el gateway no lo manda (anterior a las herramientas)
    o con otra forma. Nivel: ok, info o warn (nombres desconocidos)."""
    if not isinstance(block, dict):
        return None
    status = block.get("status")
    if status == "missing":
        return "info", "plugin no instalado"
    if status == "unknown":
        return "info", "sin comprobar (OpenClaw no está conectado)"
    if status != "ok":
        return "warn", "el plugin Fogar no responde bien" + _update_note(block)
    families = block.get("families")
    names = ", ".join(families) if isinstance(families, dict) else ""
    devices = block.get("devices")
    devices = devices if isinstance(devices, int) and not isinstance(devices, bool) else 0
    text = (
        f"plugin Fogar v{block.get('version') or '?'} ({names or 'sin familias'}) · "
        f"{devices} aparato{'' if devices == 1 else 's'}"
    )
    unknown = block.get("unknown_tools")
    shown = [n for n in unknown if isinstance(n, str)] if isinstance(unknown, list) else []
    if shown:
        return "warn", (
            f"{text} · hay aparatos con herramientas que el plugin no conoce ({', '.join(shown)}): "
            "actualiza el plugin Fogar" + (_update_note(block) or " (fogar-gw plugin check)")
        )
    note = _update_note(block)
    return ("info" if note else "ok"), text + note
