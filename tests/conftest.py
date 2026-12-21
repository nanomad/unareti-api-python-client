"""Test helpers: synthetic CURVE files (no real customer data)."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime, timedelta

from unareti.curve import LOCAL_TZ

POD = "IT012E00000001"
HEADER = (
    "POD;DATA;ORA;FL_ORA_LEGALE;ATTIVA_PRELEVATA;ATTIVA_IMMESSA;"
    "REATTIVA_CAPACITIVA_IMMESSA;REATTIVA_CAPACITIVA_PRELEVATA;"
    "REATTIVA_INDUTTIVA_IMMESSA;REATTIVA_INDUTTIVA_PRELEVATA;PICCO_PRELEVATA;"
    "CONSUMO_PICCO_IMMESSA;TIPO_DATO;"
)


def curve_csv(
    pod: str, first: date, last: date, consumed: str = "0,025", returned: str = ""
) -> str:
    """A CURVE CSV with one row per 15 minutes of local wall-clock time."""
    lines = [HEADER]
    t = datetime(first.year, first.month, first.day, tzinfo=LOCAL_TZ).astimezone(UTC)
    while (local := t.astimezone(LOCAL_TZ)).date() <= last:
        lines.append(
            f"{pod};{local:%Y%m%d};{local:%H%M%S};1;{consumed};{returned};;;;0,0;3,0;;E;"
        )
        t += timedelta(minutes=15)
    return "\n".join(lines) + "\n"


def make_zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()
