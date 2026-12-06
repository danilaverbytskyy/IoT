from contextlib import closing
from datetime import datetime
import subprocess
import sys
from tempfile import TemporaryFile

import pytest

from scripts import extract_data
from scripts.benchmark_support import DB_DIR, connect_database, load_sql, temporary_database
from scripts.extract_data import prepare_measurements, read_measurements


@pytest.fixture
def database():
    with closing(connect_database()) as admin:
        admin.autocommit = True
        with temporary_database(admin, "iot_mvp_test") as name:
            with closing(connect_database(dbname=name)) as conn, conn.cursor() as cursor:
                conn.autocommit = True
                cursor.execute(load_sql("create_tables_indexes.sql"))
                yield name, cursor


def test_rejects_malformed_and_invalid_measurements(tmp_path):
    path = tmp_path / "data.txt"
    path.write_text(
        "2004-03-01 10:00:00.001 7 1 11 45 100 2.8\n"
        "2004-03-01 10:00:01.001 8 1 61 45 100 2.8\n"
        "2004-03-01 10:00:02.001 9 56 11 45 100 2.8\n"
        "2004-03-01 10:00:03.001 10 1 11 45 100\n"
        "2004-02-31 10:00:04.001 11 1 11 45 100 2.8\n"
        "2004-03-01 10:00:05.001 12 1 11 45 100 2.8 extra\n",
        encoding="utf-8",
    )
    raw, total, malformed = read_measurements(path)
    prepared = prepare_measurements(raw)
    assert (total, malformed, len(raw) - len(prepared)) == (6, 2, 3)
    assert prepared["epoch"].tolist() == [7]
    assert prepared["datetime"].tolist() == [datetime(2004, 3, 1, 10, 0, 0, 1000)]


def test_import_preserves_distinct_times_and_skips_repeats(database, monkeypatch, tmp_path):
    name, cursor = database
    monkeypatch.setenv("PGDATABASE", name)
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    path = tmp_path / "data.txt"
    path.write_text(
        "2004-03-01 10:00:00.001 7 1 11 45 100 2.8\n"
        "2004-03-01 10:00:00.001000 8 1 12 45 100 2.8\n"
        "2004-03-01 10:00:01.001 7 1 13 45 100 2.8\n",
        encoding="utf-8",
    )
    script = DB_DIR.parent / "scripts" / "extract_data.py"
    command = [sys.executable, str(script), str(path)]
    first = subprocess.run(command, check=True, capture_output=True, text=True, encoding="utf-8").stdout
    repeat = subprocess.run(command, check=True, capture_output=True, text=True, encoding="utf-8").stdout
    assert "Повторов в файле: 1" in first
    assert "Загружено: 2" in first
    assert "Уже есть в БД: 2" in repeat
    assert "Загружено: 0" in repeat
    cursor.execute("SELECT epoch, temperature FROM public.sensors_data ORDER BY datetime")
    assert cursor.fetchall() == [(7, 11.0), (7, 13.0)]


def test_import_with_windows_newline_defaults(database, monkeypatch, tmp_path):
    name, cursor = database
    path = tmp_path / "data.txt"
    path.write_bytes(
        b"2004-03-01 10:00:00.001 7 1 11 45 100 2.8\r\n"
        b"2004-03-01 10:00:01.001 7 1 13 45 100 2.8\r\n"
    )
    raw, _, _ = read_measurements(path)
    data = prepare_measurements(raw)

    def windows_temporary_file(**options):
        options.setdefault("newline", "\r\n")
        return TemporaryFile(**options)

    monkeypatch.setenv("PGDATABASE", name)
    monkeypatch.setattr("pandas.io.formats.csvs.os.linesep", "\r\n")
    monkeypatch.setattr(extract_data, "TemporaryFile", windows_temporary_file)

    assert extract_data.insert_measurements(data) == 2
    cursor.execute("SELECT temperature FROM public.sensors_data ORDER BY datetime")
    assert cursor.fetchall() == [(11.0,), (13.0,)]


def test_hourly_counts_match_after_refresh(database):
    _, cursor = database
    cursor.execute("""
        INSERT INTO public.sensors_data (datetime, mote_id, temperature) VALUES
            ('2004-03-01 09:59:59', 1, 50),
            ('2004-03-01 10:00:00', 1, 10),
            ('2004-03-01 10:01:00', 1, 20),
            ('2004-03-01 10:02:00', 1, NULL),
            ('2004-03-01 10:01:00', 2, 30),
            ('2004-03-01 11:00:00', 1, 40)
    """)
    cursor.execute(load_sql("create_hourly_temperature.sql"))
    period = {"start_at": "2004-03-01 10:00:00", "end_at": "2004-03-01 11:00:00"}
    raw = load_sql("queries/hourly_temperature.sql")
    materialized = load_sql("queries/hourly_temperature_materialized.sql")
    refresh = load_sql("refresh_hourly_temperature.sql")
    hour = datetime(2004, 3, 1, 10)
    expected = [(hour, 1, 15.0, 10.0, 20.0, 2), (hour, 2, 30.0, 30.0, 30.0, 1)]

    cursor.execute(raw, period)
    assert cursor.fetchall() == expected
    cursor.execute(materialized, period)
    assert cursor.fetchall() == []
    cursor.execute(refresh, period)
    cursor.execute(materialized, period)
    assert cursor.fetchall() == expected

    cursor.execute("""
        INSERT INTO public.sensors_data (datetime, mote_id, temperature)
        VALUES ('2004-03-01 10:45:00', 1, 30)
    """)
    cursor.execute(refresh, period)
    cursor.execute(raw, period)
    expected[0] = (hour, 1, 20.0, 10.0, 30.0, 3)
    assert cursor.fetchall() == expected
    cursor.execute(materialized, period)
    assert cursor.fetchall() == expected
