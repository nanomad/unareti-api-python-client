from datetime import UTC, date, datetime

from conftest import HEADER, POD, curve_csv, make_zip
from unareti.curve import parse_curve_csv, parse_curve_zip


def test_quarters_sum_into_hours():
    result = parse_curve_csv(
        curve_csv(
            POD, date(2026, 11, 1), date(2026, 11, 1), consumed="0,025", returned="0,01"
        )
    )
    hours = result[POD]
    assert len(hours) == 24
    # Rome is UTC+1 in November: local midnight is 23:00 UTC the day before.
    assert hours[0].start == datetime(2026, 10, 31, 23, tzinfo=UTC)
    assert hours[0].consumed == 0.1
    assert hours[0].returned == 0.04


def test_empty_values_count_as_zero():
    hours = parse_curve_csv(
        curve_csv(POD, date(2026, 11, 1), date(2026, 11, 1), returned="")
    )[POD]
    assert all(h.returned == 0.0 for h in hours)


def test_dst_end_repeated_hour_is_kept_apart():
    # 2026-10-25: 02:00-02:59 local happens twice. Write it twice explicitly.
    rows = [HEADER]
    for hhmm in ("0100", "0200", "0200", "0300"):
        rows.append(f"{POD};20261025;{hhmm}00;1;1,0;;;;;0,0;3,0;;E;")
    hours = parse_curve_csv("\n".join(rows))[POD]
    assert [h.start.hour for h in hours] == [23, 0, 1, 2]
    assert all(h.consumed == 1.0 for h in hours)


def test_dst_start_day_has_23_hours():
    hours = parse_curve_csv(curve_csv(POD, date(2026, 3, 29), date(2026, 3, 29)))[POD]
    assert len(hours) == 23


def test_zip_merges_files_and_skips_other_entries():
    content = make_zip(
        {
            "a.csv": curve_csv(POD, date(2026, 11, 1), date(2026, 11, 1)),
            "b.csv": curve_csv("IT012E00000002", date(2026, 11, 1), date(2026, 11, 2)),
            "readme.txt": "ignored",
        }
    )
    result = parse_curve_zip(content)
    assert len(result[POD]) == 24
    assert len(result["IT012E00000002"]) == 48
