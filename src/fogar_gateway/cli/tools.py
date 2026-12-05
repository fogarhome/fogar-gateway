"""Las herramientas de los aparatos para el agente (#480) en `status` y `doctor`: el bloque
`tools` de `/system/state`, dicho en una sola frase. Solo stdlib (la CLI arranca en < 150 ms)."""

from typing import Any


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
        return "warn", "el plugin Fogar no responde bien"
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
            "actualiza el plugin Fogar"
        )
    return "ok", text
