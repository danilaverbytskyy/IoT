import argparse
from contextlib import closing
import csv
from datetime import datetime, timedelta
import json
from math import isclose
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryFile
from time import perf_counter
from uuid import uuid4

import psycopg2
from psycopg2 import sql

from benchmark_support import EXPLAIN, connect_database, load_sql


COLUMNS = "datetime, epoch, mote_id, temperature, humidity, light, voltage"
AVERAGE_TOLERANCE = 1e-9
READ_QUERIES = {
    "raw_sql": "queries/hourly_temperature.sql",
    "continuous_aggregate": "queries/hourly_temperature_materialized.sql",
}


def copy_measurements(source, target, period):
    export = source.mogrify(f"""
        COPY (
            SELECT {COLUMNS} FROM public.sensors_data
            WHERE datetime >= %(start_at)s AND datetime < %(end_at)s
            ORDER BY datetime, id
        ) TO STDOUT WITH (FORMAT CSV)
    """, period).decode()
    with TemporaryFile() as batch:
        source.copy_expert(export, batch)
        batch.seek(0)
        target.copy_expert(f"COPY public.sensors_data ({COLUMNS}) FROM STDIN WITH (FORMAT CSV)", batch)
    if target.rowcount <= 0:
        raise ValueError(f"В исходной БД нет измерений за период {period['start_at']} — {period['end_at']}.")
    return target.rowcount


def query_rows(cursor, query, period):
    cursor.execute(query, period)
    return cursor.fetchall()


def verify_results(cursor, queries, period):
    raw = query_rows(cursor, queries["raw_sql"], period)
    cached = query_rows(cursor, queries["continuous_aggregate"], period)
    if not raw or len(raw) != len(cached):
        raise ValueError("Разное или нулевое число групп в обычном запросе и Continuous Aggregate.")
    for expected, actual in zip(raw, cached):
        expected_avg, actual_avg = expected[2], actual[2]
        same_average = expected_avg == actual_avg or (
            expected_avg is not None
            and actual_avg is not None
            and isclose(expected_avg, actual_avg, rel_tol=AVERAGE_TOLERANCE, abs_tol=AVERAGE_TOLERANCE)
        )
        if expected[:2] != actual[:2] or expected[3:] != actual[3:] or not same_average:
            raise ValueError(f"Результаты расходятся для группы {expected[:2]}.")
    return len(raw), sum(row[-1] for row in raw)


def measure_reads(cursor, queries, period, runs, expected_groups):
    plans = {name: [] for name in queries}
    for run in range(runs + 1):
        for name, query in queries.items():
            cursor.execute(EXPLAIN + query, period)
            plan = cursor.fetchone()[0][0]
            if plan["Plan"]["Actual Rows"] != expected_groups:
                raise ValueError(f"{name}: замер вернул неожиданное число групп.")
            if run:
                plans[name].append(plan)

    summary = []
    for name, measured in plans.items():
        times = [plan["Execution Time"] for plan in measured]
        summary.append({
            "method": name,
            "runs": runs,
            "groups": expected_groups,
            "median_ms": median(times),
            "min_ms": min(times),
            "max_ms": max(times),
            "median_shared_hit_blocks": median(plan["Plan"].get("Shared Hit Blocks", 0) for plan in measured),
            "median_shared_read_blocks": median(plan["Plan"].get("Shared Read Blocks", 0) for plan in measured),
        })
    return summary, plans


def refresh(cursor, period):
    statement = load_sql("refresh_hourly_temperature.sql")
    start = perf_counter()
    cursor.execute(statement, period)
    return (perf_counter() - start) * 1000


def run_experiment(source, target, period, next_hour, runs):
    queries = {name: load_sql(path) for name, path in READ_QUERIES.items()}
    with source.cursor() as source_cursor, target.cursor() as cur:
        cur.execute(load_sql("create_tables_indexes.sql"))
        base_rows = copy_measurements(source_cursor, cur, period)
        cur.execute(load_sql("create_hourly_temperature.sql"))
        initial_refresh_ms = refresh(cur, period)
        cur.execute("ANALYZE")

        groups, measurements = verify_results(cur, queries, period)
        summary, plans = measure_reads(cur, queries, period, runs, groups)

        new_rows = copy_measurements(source_cursor, cur, next_hour)
        if query_rows(cur, queries["continuous_aggregate"], next_hour):
            raise ValueError("Новый час уже содержится в Continuous Aggregate до обновления.")
        incremental_refresh_ms = refresh(cur, next_hour)
        new_groups, new_measurements = verify_results(cur, queries, next_hour)

        cur.execute("SELECT current_setting('server_version'), extversion FROM pg_extension WHERE extname='timescaledb'")
        postgres_version, timescale_version = cur.fetchone()

    refreshes = [
        dict(phase="initial", **period, input_rows=base_rows, temperature_count=measurements,
             groups=groups, refresh_ms=initial_refresh_ms),
        dict(phase="incremental", **next_hour, input_rows=new_rows, temperature_count=new_measurements,
             groups=new_groups, refresh_ms=incremental_refresh_ms),
    ]
    metadata = {
        "postgres_version": postgres_version,
        "timescaledb_version": timescale_version,
        "period": period,
        "incremental_period": next_hour,
        "average_absolute_and_relative_tolerance": AVERAGE_TOLERANCE,
        "warmups_per_query": 1,
        "measured_runs_per_query": runs,
        "read_time": "Server Execution Time from " + EXPLAIN.strip(),
        "refresh_time": "Client elapsed time for one CALL per phase",
    }
    return summary, refreshes, metadata, plans


def run_in_temporary_database(period, next_hour, runs):
    name = f"iot_aggregate_bench_{uuid4().hex[:12]}"
    with closing(connect_database()) as source, source.cursor() as admin:
        source.set_session(isolation_level="REPEATABLE READ", autocommit=True)
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
        try:
            with closing(connect_database(dbname=name)) as target, source:
                target.autocommit = True
                return run_experiment(source, target, period, next_hour, runs)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def main():
    parser = argparse.ArgumentParser(description="Сравнить SQL-агрегацию с Continuous Aggregate.")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--start-at", type=datetime.fromisoformat, default="2004-03-01 00:00:00")
    parser.add_argument("--end-at", type=datetime.fromisoformat, default="2004-03-08 00:00:00")
    parser.add_argument("--runs", type=int, default=10)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs должен быть не меньше 1")
    for bound in (args.start_at, args.end_at):
        if bound.tzinfo is not None or bound.minute or bound.second or bound.microsecond:
            parser.error("Границы периода должны совпадать с началом часа и задаваться без часового пояса")
    if args.start_at >= args.end_at:
        parser.error("Начало периода должно быть раньше конца")
    if args.output_dir.exists():
        parser.error("--output-dir должен указывать на новый каталог")

    period = {"start_at": str(args.start_at), "end_at": str(args.end_at)}
    next_hour = {"start_at": str(args.end_at), "end_at": str(args.end_at + timedelta(hours=1))}
    try:
        summary, refreshes, metadata, plans = run_in_temporary_database(period, next_hour, args.runs)
        args.output_dir.mkdir(parents=True)
        for name, rows in (("summary", summary), ("refresh", refreshes)):
            with (args.output_dir / f"{name}.csv").open("w", encoding="utf-8", newline="") as output:
                writer = csv.DictWriter(output, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
        for name, data in (("metadata", metadata), ("plans", plans)):
            (args.output_dir / f"{name}.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
    except (OSError, ValueError, psycopg2.Error) as error:
        print(f"Ошибка эксперимента: {error}", file=sys.stderr)
        return 1

    print(f"Результаты эксперимента: {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
