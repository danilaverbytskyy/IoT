import argparse
from contextlib import closing
from csv import QUOTE_NONE
import os
from pathlib import Path
import sys
from tempfile import TemporaryFile

import pandas as pd
import psycopg2


DEFAULT_INPUT = Path(__file__).resolve().parents[1] / "data" / "data.txt"
REAL_COLUMNS = ["temperature", "humidity", "light", "voltage"]
VALUE_COLUMNS = ["epoch", "mote_id", *REAL_COLUMNS]
INPUT_COLUMNS = ["date", "time", *VALUE_COLUMNS]
DB_COLUMNS = ["datetime", *VALUE_COLUMNS]
MEASUREMENT_KEY = ["datetime", "mote_id"]
REAL_MAX = 3.4028234663852886e38
REAL_ROUNDS_TO_ZERO = 2 ** -150


def read_measurements(path: Path) -> tuple[pd.DataFrame, int, int]:
    total = malformed = 0
    with path.open(encoding="utf-8-sig", errors="replace") as source, TemporaryFile(
        mode="w+t", encoding="utf-8"
    ) as normalized:
        for line in source:
            total += 1
            fields = line.split()
            if len(fields) != len(INPUT_COLUMNS):
                malformed += 1
                continue
            normalized.write(" ".join(fields) + "\n")

        normalized.seek(0)
        data = pd.read_csv(
            normalized, sep=" ", header=None, names=INPUT_COLUMNS,
            dtype=str, keep_default_na=False, quoting=QUOTE_NONE,
        )
    return data, total, malformed


def prepare_measurements(data: pd.DataFrame) -> pd.DataFrame:
    date = data.pop("date")
    time = data.pop("time")
    timestamp_format = date.str.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}") & time.str.fullmatch(
        r"[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?"
    )
    data["datetime"] = pd.to_datetime(
        (date + " " + time).where(timestamp_format), format="ISO8601", errors="coerce"
    )
    integer_keys = data["epoch"].str.fullmatch(r"[+-]?[0-9]+") & data["mote_id"].str.fullmatch(
        r"[+-]?[0-9]+"
    )
    data[VALUE_COLUMNS] = data[VALUE_COLUMNS].apply(pd.to_numeric, errors="coerce")
    valid = (
        data["datetime"].notna()
        & integer_keys
        & data["epoch"].between(-(2**31), 2**31 - 1)
        & data["mote_id"].between(1, 55)
        & data["temperature"].between(-60, 60)
        & data["humidity"].between(0, 100)
        & data["light"].between(0, REAL_MAX)
        & data["voltage"].between(1.5, 3.5)
    )
    prepared = data.loc[valid, DB_COLUMNS]
    measurements = prepared[REAL_COLUMNS]
    # PostgreSQL rejects nonzero REAL inputs that round to zero.
    underflow = measurements.ne(0) & measurements.abs().le(REAL_ROUNDS_TO_ZERO)
    prepared = prepared.loc[~underflow.any(axis=1)].copy()
    prepared[["epoch", "mote_id"]] = prepared[["epoch", "mote_id"]].astype("int64")
    return prepared


def insert_measurements(data: pd.DataFrame) -> int:
    if data.empty:
        return 0

    with TemporaryFile(mode="w+t", encoding="utf-8", newline="") as csv_file:
        data.to_csv(csv_file, index=False, header=False, lineterminator="\n")
        csv_file.seek(0)

        columns = ", ".join(DB_COLUMNS)
        with closing(psycopg2.connect(
            dbname=os.environ.get("PGDATABASE", "iot_db"),
            user=os.environ.get("PGUSER", "postgres"),
            password=os.environ.get("PGPASSWORD", "postgrespassword"),
            host=os.environ.get("PGHOST", "localhost"),
            port=os.environ.get("PGPORT", "5433"),
        )) as conn:
            conn.set_session(isolation_level="READ COMMITTED")
            with conn, conn.cursor() as cur:
                cur.execute(f"""
                    CREATE TEMP TABLE sensor_import ON COMMIT DROP AS
                    SELECT {columns} FROM sensors_data WITH NO DATA
                """)
                cur.copy_expert(
                    f"COPY pg_temp.sensor_import ({columns}) FROM STDIN WITH (FORMAT CSV)",
                    csv_file,
                )
                cur.execute("ANALYZE pg_temp.sensor_import")
                # The current schema has no unique constraint on the measurement key.
                # Serialize writers before checking which measurements already exist.
                cur.execute("LOCK TABLE sensors_data IN SHARE ROW EXCLUSIVE MODE")
                cur.execute(f"""
                    INSERT INTO sensors_data ({columns})
                    SELECT {columns} FROM pg_temp.sensor_import AS incoming
                    WHERE NOT EXISTS (
                        SELECT 1 FROM sensors_data AS existing
                        WHERE existing.datetime = incoming.datetime
                          AND existing.mote_id = incoming.mote_id
                    )
                    ORDER BY incoming.datetime
                """)
                return cur.rowcount


def main() -> int:
    parser = argparse.ArgumentParser(description="Загрузить измерения датчиков в sensors_data.")
    parser.add_argument("path", nargs="?", type=Path, default=DEFAULT_INPUT, help="Путь к файлу измерений")
    args = parser.parse_args()

    try:
        raw, total, malformed = read_measurements(args.path)
        valid = prepare_measurements(raw)
        invalid_values = len(raw) - len(valid)
        unique = valid.drop_duplicates(subset=MEASUREMENT_KEY, keep="first")
        inserted = insert_measurements(unique)
    except (OSError, psycopg2.Error) as error:
        print(f"Ошибка загрузки: {error}", file=sys.stderr)
        return 1

    print(f"Строк в файле: {total}")
    print(f"Отклонено: {malformed + invalid_values} (формат: {malformed}, значения: {invalid_values})")
    print(f"Повторов в файле: {len(valid) - len(unique)}")
    print(f"Уже есть в БД: {len(unique) - inserted}")
    print(f"Загружено: {inserted}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
