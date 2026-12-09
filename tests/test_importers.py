from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from budline.stations.fields import (
    Quantity,
    UnitError,
    compass_to_degrees,
    normalise_unit,
    parse_number,
    to_canonical,
)
from budline.stations.importers import (
    ColumnBinding,
    MappedCsvImporter,
    Toa5Importer,
    WeatherLinkImporter,
    decode,
    detect,
    read_file,
)

FIX = Path(__file__).parent / "fixtures" / "loggers"
PACIFIC = ZoneInfo("America/Los_Angeles")


def toa5(rows, unit="Deg C"):
    head = (
        '"TOA5","S","CR300","1","x","p","1","T"\n'
        '"TIMESTAMP","RECORD","AirTC_Avg"\n'
        f'"TS","RN","{unit}"\n'
        '"","","Avg"\n'
    )
    return head + "".join(r + "\n" for r in rows)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1.5", 1.5), (' "2" ', 2.0), ("NAN", None), ("---", None), ("", None), (None, None), ("abc", None)],
)
def test_parse_number(raw, expected):
    assert parse_number(raw) == expected


@pytest.mark.parametrize(("text", "deg"), [("N", 0.0), ("ssw", 202.5), ("NW", 315.0), ("X", None)])
def test_compass(text, deg):
    assert compass_to_degrees(text) == deg


def test_unit_normalisation():
    assert normalise_unit(Quantity.TEMPERATURE, "Deg C") == "C"
    assert normalise_unit(Quantity.SPEED, "meters/second") == "m/s"
    assert normalise_unit(Quantity.HUMIDITY, "%") == "%"
    assert normalise_unit(Quantity.SPEED, None) is None
    with pytest.raises(UnitError):
        normalise_unit(Quantity.TEMPERATURE, "Rankine")


def test_to_canonical():
    assert to_canonical(Quantity.TEMPERATURE, 32, "F") == pytest.approx(0)
    assert to_canonical(Quantity.SPEED, 10, "mph") == pytest.approx(4.4704)
    assert to_canonical(Quantity.HUMIDITY, 55, "%") == 55


def test_binding_rejects_unknown_field():
    with pytest.raises(ValueError):
        ColumnBinding("x", "soil_moisture")


def test_toa5_parses_tower_file():
    imp = Toa5Importer(PACIFIC, upper_column="AirTC_10m_Avg")
    res = imp.parse(read_file(FIX / "orchard_tower_toa5.dat"), "nw-tower")
    assert res.ok, res.errors
    assert res.meta["station_name"] == "NW_Tower"
    assert res.meta["table"] == "Frost5"
    assert len(res.readings) == 5
    first = res.readings[0]
    assert first.air_temp_c == pytest.approx(0.84)
    assert first.upper_temp_c == pytest.approx(3.11)
    assert first.upper_temp_c - first.air_temp_c == pytest.approx(2.27)
    assert first.battery_v == pytest.approx(12.61)
    assert first.observed_utc == datetime(2025, 4, 12, 8, 0, tzinfo=UTC)
    assert res.readings[2].air_temp_c is None


def test_toa5_without_upper_binding_ignores_column():
    res = Toa5Importer(PACIFIC).parse(read_file(FIX / "orchard_tower_toa5.dat"), "t")
    assert all(r.upper_temp_c is None for r in res.readings)


def test_toa5_fahrenheit_units_converted():
    res = Toa5Importer(PACIFIC).parse(toa5(['"2025-04-12 01:00:00",1,32.0'], unit="Deg F"), "s")
    assert res.readings[0].air_temp_c == pytest.approx(0.0)


def test_toa5_bad_unit_reported():
    res = Toa5Importer(PACIFIC).parse(toa5(['"2025-04-12 01:00:00",1,32.0'], unit="Deg R"), "s")
    assert not res.ok
    assert res.errors[0].line == 3


def test_toa5_rejects_other_formats():
    res = Toa5Importer(PACIFIC).parse('"TOB1","x"\na\nb\nc\n', "s")
    assert not res.ok
    res = Toa5Importer(PACIFIC).parse('"TOA5"\n', "s")
    assert "four header lines" in res.errors[0].message


def test_toa5_row_problems_are_collected():
    rows = [
        '"2025-04-12 01:00:00",5,1.0',
        '"garbage",6,1.0',
        '"2025-04-12 01:10:00",7',
        "",
        '"2025-04-12 01:15:00",1,1.1',
    ]
    res = Toa5Importer(PACIFIC).parse(toa5(rows), "s")
    assert [e.line for e in res.errors] == [6, 7]
    assert res.skipped == 1
    assert len(res.readings) == 2
    assert res.meta["record_reset_line"] == "9"


def test_toa5_fall_back_hour_uses_second_fold():
    stamps = ["01:30", "01:45", "01:00", "01:15"]
    res = Toa5Importer(PACIFIC).parse(toa5([f'"2025-11-02 {t}:00",{i},4.0' for i, t in enumerate(stamps)]), "s")
    utc = [r.observed_utc for r in res.readings]
    assert utc == sorted(utc)


def test_weatherlink_parses_stacked_header():
    res = WeatherLinkImporter(PACIFIC).parse(read_file(FIX / "hilltop_weatherlink.txt"), "hilltop")
    assert res.ok, res.errors
    assert len(res.readings) == 4
    assert res.skipped == 1
    first = res.readings[0]
    assert first.air_temp_c == pytest.approx(0.833, abs=0.01)
    assert first.rh_pct == 84
    assert first.wind_dir_deg == 202.5
    assert first.wind_speed_mps == pytest.approx(0.447, abs=1e-3)
    assert res.readings[1].wind_dir_deg is None
    assert res.readings[2].air_temp_c is None
    assert res.readings[3].observed_at.hour == 12


def test_weatherlink_metric_config():
    text = "Date\tTime\tTemp\n\t\tOut\n04/12/25\t13:15\t-1.5\n"
    res = WeatherLinkImporter(PACIFIC, temp_unit="C").parse(text, "s")
    assert res.readings[0].air_temp_c == -1.5
    assert res.readings[0].observed_at.hour == 13


def test_weatherlink_midnight_and_bad_rows():
    text = "Date\tTime\tTemp\n\t\tOut\n04/12/25\t12:05a\t30\n04/12/25\t99:99\t30\n04/12/25\n"
    res = WeatherLinkImporter(PACIFIC).parse(text, "s")
    assert res.readings[0].observed_at.hour == 0
    assert [e.line for e in res.errors] == [4, 5]


def test_weatherlink_missing_columns():
    res = WeatherLinkImporter(PACIFIC).parse("A\tB\nc\td\n1\t2\n", "s")
    assert not res.ok


def _packhouse_importer(**kw):
    return MappedCsvImporter(
        timestamp_column="ts",
        bindings=[
            ColumnBinding("temp_f", "air_temp_c", "F"),
            ColumnBinding("humidity", "rh_pct"),
            ColumnBinding("wind_mph", "wind_speed_mps", "mph"),
            ColumnBinding("gust_mph", "wind_speed_mps", "mph"),
        ],
        tz=PACIFIC,
        station_column="station",
        **kw,
    )


def test_mapped_csv():
    res = _packhouse_importer().parse(read_file(FIX / "packhouse_export.csv"), "packhouse")
    assert len(res.readings) == 3
    assert [r.station_id for r in res.readings] == ["packhouse", "packhouse", "lower-block"]
    assert res.readings[2].wind_speed_mps is None
    assert res.readings[0].air_temp_c == pytest.approx(1.17, abs=0.01)
    assert res.meta["unbound_columns"] == "gust_mph"
    assert [e.line for e in res.errors] == [5]


def test_mapped_csv_needs_zone_for_naive_times():
    imp = MappedCsvImporter("ts", [ColumnBinding("t", "air_temp_c")])
    res = imp.parse("ts,t\n2025-04-12T01:00:00,1\n2025-04-12T01:00:00Z,2\n", "s")
    assert len(res.readings) == 1
    assert res.readings[0].air_temp_c == 2
    assert res.errors[0].line == 2
    assert "no zone" in res.errors[0].message


def test_mapped_csv_epoch():
    imp = MappedCsvImporter("ts", [ColumnBinding("t", "air_temp_c")], timestamp_format="epoch")
    res = imp.parse("ts,t\n1744444800,1\n", "s")
    assert res.readings[0].observed_at == datetime(2025, 4, 12, 8, 0, tzinfo=UTC)


def test_mapped_csv_header_problems():
    imp = MappedCsvImporter("ts", [])
    assert not imp.parse("", "s").ok
    assert "missing" in imp.parse("a,b\n1,2\n", "s").errors[0].message


def test_detect():
    assert isinstance(detect(read_file(FIX / "orchard_tower_toa5.dat"), PACIFIC), Toa5Importer)
    assert isinstance(detect(read_file(FIX / "hilltop_weatherlink.txt"), PACIFIC), WeatherLinkImporter)
    assert detect("a,b\n", PACIFIC) is None
    assert detect("", PACIFIC) is None


def test_detect_skips_tab_files_that_are_not_weatherlink():
    assert detect("Temp\tHum\n1\t2\n", PACIFIC) is None
    assert detect("Date\tTime\tTemp\n", PACIFIC) is None


def test_read_file_falls_back_to_cp1252(tmp_path):
    p = tmp_path / "x.csv"
    p.write_bytes("temp\n21°\n".encode("cp1252"))
    assert "21°" in read_file(p)


def test_decode_strips_bom_and_never_fails():
    assert decode(b"\xef\xbb\xbfabc") == "abc"
    assert decode(bytes([0x81, 0x8d])) == "\x81\x8d"


def test_read_file_missing(tmp_path):
    with pytest.raises(FileNotFoundError):
        read_file(tmp_path / "nope.dat")


def test_weatherlink_comma_export_is_detected():
    text = "Date,Time,Temp\n,,Out\n04/12/25,1:00a,33.5\n"
    imp = detect(text, PACIFIC)
    assert isinstance(imp, WeatherLinkImporter)
    assert imp.parse(text, "s").readings[0].air_temp_c == pytest.approx(0.833, abs=0.01)
