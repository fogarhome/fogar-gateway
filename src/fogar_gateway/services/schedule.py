"""Horas del hogar: su zona horaria y cuándo toca una hora local. Sin E/S.

Todo se compara en UTC: restar o comparar dos horas de la misma `ZoneInfo` ignora el cambio de hora.
"""

import logging
from bisect import bisect_left
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import Final
from zoneinfo import ZoneInfo, available_timezones

from fogar_gateway.services.reconnection import describe_error

logger = logging.getLogger(__name__)

# En el orden de `date.weekday()`.
DAYS: Final = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def is_timezone(name: str) -> bool:
    """Un nombre IANA que este gateway sabe usar. La lista, y no `ZoneInfo(name)`: distingue
    mayúsculas en cualquier disco y no acepta carpetas (`Europe`) ni rutas."""
    return name in available_timezones()


def load_zone(name: str | None) -> ZoneInfo | None:
    """La zona guardada; None sin ella o si ya no se puede cargar."""
    if name is None:
        return None
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError) as e:
        logger.warning(f"No se pudo cargar la zona horaria del hogar ({describe_error(e)})")
        return None


def _to_utc(local: datetime, tz: ZoneInfo) -> datetime:
    """El instante de una hora local (sin zona). La que se repite al atrasar el reloj es la primera;
    la que no existe al adelantarlo, el primer momento válido (02:30 → 03:00)."""
    first = local.replace(tzinfo=tz, fold=0)
    start, end = first.replace(fold=1).astimezone(UTC), first.astimezone(UTC)
    if start >= end:
        return end
    # En un hueco, `fold=1` cae antes del cambio y `fold=0` en él o después: se busca el cambio.
    before, start = first.utcoffset(), start.replace(microsecond=0)
    gap = range(int((end - start).total_seconds()))
    jump = bisect_left(
        gap, True,
        key=lambda s: (start + timedelta(seconds=s)).astimezone(tz).utcoffset() != before,
    )
    return start + timedelta(seconds=jump)


def next_occurrence(
    local: datetime, days: Collection[str], tz: ZoneInfo, after: datetime
) -> datetime:
    """Cuándo toca, en UTC. `local`: fecha y hora del hogar, sin zona; `after`: con zona.

    Sin `days` es ese único momento, aunque ya haya pasado (quien llama decide). Con `days`
    (de `DAYS`), la primera vez a esa hora, en uno de esos días y desde `local`, que sea
    estrictamente posterior a `after`."""
    if not days:
        return _to_utc(local, tz)
    # Desde la víspera: donde el reloj salta un día entero, la hora de ayer puede caer hoy.
    first = max(local.date(), after.astimezone(tz).date() - timedelta(days=1))
    for n in range(10):  # la víspera, una semana y el margen de un día saltado
        day = first + timedelta(days=n)
        if DAYS[day.weekday()] in days:
            at = _to_utc(datetime.combine(day, local.time()), tz)
            if at > after:
                return at
    raise ValueError("days")
