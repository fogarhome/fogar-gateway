"""Las horas del hogar: `next_occurrence` y los nombres de zona."""

import random
import subprocess
import sys
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from fogar_gateway.services.schedule import DAYS, is_timezone, load_zone, next_occurrence

MADRID = ZoneInfo("Europe/Madrid")
LONG_AGO = datetime(2000, 1, 1, tzinfo=UTC)


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


@pytest.mark.parametrize("zone, local, expected", [
    ("Europe/Madrid", datetime(2026, 12, 26, 9), _utc(2026, 12, 26, 8)),
    ("Europe/Madrid", datetime(2026, 7, 1, 9), _utc(2026, 7, 1, 7)),
    # Marzo: de las 2:00 se pasa a las 3:00. Lo que no existe sale a las 3:00, no a las 3:30.
    ("Europe/Madrid", datetime(2027, 3, 28, 1, 59, 59), _utc(2027, 3, 28, 0, 59, 59)),
    ("Europe/Madrid", datetime(2027, 3, 28, 2), _utc(2027, 3, 28, 1)),
    ("Europe/Madrid", datetime(2027, 3, 28, 2, 30), _utc(2027, 3, 28, 1)),
    ("Europe/Madrid", datetime(2027, 3, 28, 2, 59, 59, 999999), _utc(2027, 3, 28, 1)),
    ("Europe/Madrid", datetime(2027, 3, 28, 3), _utc(2027, 3, 28, 1)),
    # Octubre: las 2:30 pasan dos veces; vale la primera, aunque `local` diga `fold=1`.
    ("Europe/Madrid", datetime(2026, 10, 25, 2, 30), _utc(2026, 10, 25, 0, 30)),
    ("Europe/Madrid", datetime(2026, 10, 25, 2, 30, fold=1), _utc(2026, 10, 25, 0, 30)),
    ("Europe/Madrid", datetime(2026, 10, 25, 3), _utc(2026, 10, 25, 2)),
    # Salto de media hora, y uno de un día entero (Samoa no tuvo 30 de diciembre de 2011).
    ("Australia/Lord_Howe", datetime(2026, 10, 4, 2, 15), _utc(2026, 10, 3, 15, 30)),
    ("Pacific/Apia", datetime(2011, 12, 30, 9), _utc(2011, 12, 30, 10)),
])
def test_one_time(zone, local, expected):
    # Sin días no mira `after`: lo que ya pasó lo decide quien llama.
    for after in (LONG_AGO, _utc(2100, 1, 1)):
        assert next_occurrence(local, (), ZoneInfo(zone), after) == expected


def test_weekly_starts_on_the_first_chosen_day_and_is_strictly_after():
    monday_9 = datetime(2026, 12, 28, 9)
    first = next_occurrence(datetime(2026, 12, 25, 9), ["mon"], MADRID, LONG_AGO)
    assert first == monday_9.replace(tzinfo=MADRID).astimezone(UTC)
    assert next_occurrence(datetime(2026, 12, 25, 9), ["mon"], MADRID, first) == first + timedelta(days=7)
    # Una serie atrasada salta a la próxima, no a cada una de las perdidas.
    assert next_occurrence(datetime(2026, 1, 5, 9), ["mon"], MADRID, _utc(2026, 12, 25)) == first


def test_daily_keeps_the_local_hour_through_both_changes():
    for start in (datetime(2027, 3, 27, 2, 30), datetime(2027, 10, 30, 2, 30)):
        at, seen = LONG_AGO, []
        for _ in range(3):
            at = next_occurrence(start, DAYS, MADRID, at)
            seen.append(at.astimezone(MADRID).replace(tzinfo=None))
        hours = [s.strftime("%H:%M") for s in seen]
        assert [s.date() - start.date() for s in seen] == [timedelta(days=n) for n in range(3)]
        assert hours == ["02:30", "03:00" if start.month == 3 else "02:30", "02:30"]


def test_unknown_days_fail_instead_of_looping():
    with pytest.raises(ValueError):
        next_occurrence(datetime(2026, 1, 1), ["lunes"], MADRID, LONG_AGO)


def _first_minute_at_or_after(local: datetime, tz: ZoneInfo) -> datetime:
    """Oráculo: el primer minuto real cuyo reloj, ese día o después, ya marca `local`."""
    at = local.replace(tzinfo=UTC) - timedelta(hours=16)
    while at.astimezone(tz).replace(tzinfo=None) < local:
        at += timedelta(minutes=1)
    return at


# Saltos a medianoche (Beirut, La Habana, Santiago), de media hora, sin cambio y lejos de UTC.
ZONES = ("Europe/Madrid", "America/New_York", "Asia/Beirut", "America/Havana", "America/Santiago",
         "Australia/Lord_Howe", "Asia/Kolkata", "Pacific/Kiritimati", "UTC")


@pytest.mark.parametrize("zone", ZONES)
def test_properties(zone):
    rnd, tz = random.Random(zone), ZoneInfo(zone)
    changes = [
        d for n in range(730) if (d := date(2026, 1, 1) + timedelta(days=n))
        and datetime.combine(d, time(), tz).utcoffset()
        != datetime.combine(d + timedelta(days=1), time(), tz).utcoffset()
    ]
    for i in range(60):
        # La mitad, pegadas a un cambio de hora, que es donde se rompe.
        day = rnd.choice(changes) if changes and i % 2 else date(2026, 1, 1) + timedelta(rnd.randrange(730))
        local = datetime.combine(day, time(rnd.randrange(24 if i % 4 else 4), rnd.randrange(60)))
        assert next_occurrence(local, (), tz, LONG_AGO) == _first_minute_at_or_after(local, tz)

        days = rnd.sample(DAYS, rnd.randint(1, 7))
        after = local.replace(tzinfo=UTC) + timedelta(minutes=rnd.randrange(-20_000, 20_000))
        got = next_occurrence(local, days, tz, after)
        candidates = [
            _first_minute_at_or_after(local + timedelta(days=n), tz) for n in range(24)
            if DAYS[(local + timedelta(days=n)).weekday()] in days
        ]
        assert got == min(c for c in candidates if c > after)


def test_zone_names():
    # Los navegadores siguen dando nombres antiguos.
    for name in ("Europe/Madrid", "UTC", "Asia/Calcutta", "Europe/Kiev", "America/Buenos_Aires"):
        assert is_timezone(name)
        assert load_zone(name) is not None
    assert load_zone(None) is None
    for bad in ("Nowhere/City", "Europe", "../x", "x\0"):
        assert load_zone(bad) is None


def test_zones_without_system_data():
    """Un Linux sin /usr/share/zoneinfo: los datos salen del paquete `tzdata`."""
    code = (
        "from fogar_gateway.services.schedule import is_timezone, load_zone\n"
        "import zoneinfo; assert zoneinfo.TZPATH == ()\n"
        "assert is_timezone('Asia/Calcutta') and load_zone('Europe/Madrid')"
    )
    subprocess.run([sys.executable, "-c", code], env={"PYTHONTZPATH": ""}, check=True, timeout=60)
