"""Parse CURVE exports into hourly energy totals.

A CURVE zip holds one CSV per POD, ';'-separated, decimal comma, one row per
15-minute interval:

    POD;DATA;ORA;FL_ORA_LEGALE;ATTIVA_PRELEVATA;ATTIVA_IMMESSA;...;TIPO_DATO;

DATA is yyyymmdd and ORA is hhmmss, the local (Europe/Rome) start of the interval.
ATTIVA_PRELEVATA is energy taken from the grid and ATTIVA_IMMESSA energy fed into
it, both in kWh for the interval.
"""

from __future__ import annotations

import csv
import io
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo("Europe/Rome")


@dataclass(frozen=True)
class HourlyEnergy:
    start: datetime
    """Start of the hour, in UTC."""
    consumed: float
    """kWh taken from the grid (A+)."""
    returned: float
    """kWh fed into the grid (A-)."""


def _number(value: str | None) -> float:
    value = (value or "").strip()
    return float(value.replace(",", ".")) if value else 0.0


def parse_curve_csv(text: str) -> dict[str, list[HourlyEnergy]]:
    """Return hourly totals per POD, sorted by time.

    A repeated (POD, DATA, ORA) is read as the second pass through the hour
    that repeats when daylight saving time ends.
    """
    seen: set[tuple[str, str, str]] = set()
    hours: dict[str, dict[datetime, list[float]]] = defaultdict(
        lambda: defaultdict(lambda: [0.0, 0.0])
    )
    for row in csv.DictReader(io.StringIO(text), delimiter=";"):
        pod, day, hhmmss = row.get("POD"), row.get("DATA"), row.get("ORA")
        if not pod or not day or not hhmmss:
            continue
        key = (pod, day, hhmmss)
        fold = 1 if key in seen else 0
        seen.add(key)
        hhmmss = hhmmss.zfill(6)
        local = datetime(
            int(day[:4]),
            int(day[4:6]),
            int(day[6:8]),
            int(hhmmss[:2]),
            int(hhmmss[2:4]),
            tzinfo=LOCAL_TZ,
            fold=fold,
        )
        hour = local.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        totals = hours[pod][hour]
        totals[0] += _number(row.get("ATTIVA_PRELEVATA"))
        totals[1] += _number(row.get("ATTIVA_IMMESSA"))
    return {
        pod: [
            HourlyEnergy(start, round(c, 6), round(r, 6))
            for start, (c, r) in sorted(by_hour.items())
        ]
        for pod, by_hour in hours.items()
    }


def parse_curve_zip(content: bytes) -> dict[str, list[HourlyEnergy]]:
    """Parse every CSV in a CURVE zip. Hours present in several files are merged
    by keeping the first file's values."""
    result: dict[str, dict[datetime, HourlyEnergy]] = defaultdict(dict)
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        for name in sorted(zf.namelist()):
            if not name.lower().endswith(".csv"):
                continue
            text = zf.read(name).decode("utf-8-sig", errors="replace")
            for pod, rows in parse_curve_csv(text).items():
                for row in rows:
                    result[pod].setdefault(row.start, row)
    return {
        pod: sorted(rows.values(), key=lambda r: r.start)
        for pod, rows in result.items()
    }
