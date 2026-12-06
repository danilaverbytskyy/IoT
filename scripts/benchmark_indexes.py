import argparse
from contextlib import closing
import csv
from datetime import datetime
import json
from pathlib import Path
from statistics import median
import sys

import psycopg2
from psycopg2 import sql

from benchmark_support import EXPLAIN, connect_database, load_sql

CONFIGURATIONS = {
    "baseline": None,
    "btree": ("iot_bench_mote_datetime_idx", "btree (mote_id, datetime)"),
    "brin": ("iot_bench_datetime_idx", "brin (datetime)"),
}


def plan_nodes(node):
    yield node
    for child in node.get("Plans", []):
        yield from plan_nodes(child)


def summarize(configuration, query, plans, index_bytes):
    used_indexes = {
        node["Index Name"]
        for plan in plans
        for node in plan_nodes(plan["Plan"])
        if "Index Name" in node and node["Actual Loops"] > 0
    }
    times = [plan["Execution Time"] for plan in plans]
    row_counts = {plan["Plan"]["Actual Rows"] for plan in plans}
    if len(row_counts) != 1 or 0 in row_counts:
        raise ValueError(f"{query}: ожидается одинаковое ненулевое число строк во всех прогонах.")

    return {
        "configuration": configuration,
        "query": query,
        "runs": len(plans),
        "rows": row_counts.pop(),
        "median_ms": median(times),
        "min_ms": min(times),
        "max_ms": max(times),
        "median_shared_hit_blocks": median(plan["Plan"]["Shared Hit Blocks"] for plan in plans),
        "median_shared_read_blocks": median(plan["Plan"]["Shared Read Blocks"] for plan in plans),
        "added_index_bytes": index_bytes,
        "used_indexes": " | ".join(sorted(used_indexes)),
    }


def run_experiment(cur, workloads, runs):
    cur.execute("SET LOCAL lock_timeout = '5s'")
    cur.execute("LOCK TABLE public.sensors_data IN SHARE MODE")
    cur.execute("ANALYZE public.sensors_data")
    cur.execute("""
        SELECT current_setting('server_version'), extversion
        FROM pg_extension WHERE extname = 'timescaledb'
    """)
    postgres_version, timescale_version = cur.fetchone()
    cur.execute("""
        SELECT name, setting, unit
        FROM pg_settings
        WHERE name IN ('work_mem', 'shared_buffers', 'jit', 'max_parallel_workers_per_gather')
        ORDER BY name
    """)
    settings = {name: {"setting": setting, "unit": unit} for name, setting, unit in cur.fetchall()}
    cur.execute("""
        SELECT indexname, indexdef, hypertable_index_size(format('%I.%I', schemaname, indexname)::regclass)
        FROM pg_indexes
        WHERE schemaname = 'public' AND tablename = 'sensors_data'
        ORDER BY indexname
    """)
    base_indexes = [
        {"name": name, "definition": definition, "bytes": size}
        for name, definition, size in cur.fetchall()
    ]
    cur.execute("SELECT COUNT(*) FROM public.sensors_data")
    dataset_rows = cur.fetchone()[0]
    metadata = {
        "postgres_version": postgres_version,
        "timescaledb_version": timescale_version,
        "dataset_rows": dataset_rows,
        "settings": settings,
        "baseline_indexes": base_indexes,
        "configuration_order": list(CONFIGURATIONS),
        "configurations": CONFIGURATIONS,
        "warmups_per_query_per_configuration": 1,
        "measured_runs_per_query_per_configuration": runs,
        "explain": EXPLAIN.strip(),
        "workloads": {
            name: {"parameters": parameters, "sql": query}
            for name, (query, parameters) in workloads.items()
        },
    }

    plans_by_configuration = {}
    summary = []
    baseline_rows = {}
    for configuration, index in CONFIGURATIONS.items():
        cur.execute("SAVEPOINT benchmark_configuration")
        index_bytes = 0
        if index:
            name, definition = index
            cur.execute(sql.SQL("CREATE INDEX {} ON public.sensors_data USING {}").format(
                sql.Identifier(name), sql.SQL(definition)
            ))
            cur.execute("SELECT hypertable_index_size(%s::regclass)", (f"public.{name}",))
            index_bytes = cur.fetchone()[0]

        measured = {name: [] for name in workloads}
        for run in range(runs + 1):
            for name, (query, parameters) in workloads.items():
                cur.execute(EXPLAIN + query, parameters)
                plan = cur.fetchone()[0][0]
                if run:
                    measured[name].append(plan)

        for name, plans in measured.items():
            row = summarize(configuration, name, plans, index_bytes)
            if row["rows"] != baseline_rows.setdefault(name, row["rows"]):
                raise ValueError(f"{name}: конфигурации вернули разное число строк.")
            summary.append(row)
        plans_by_configuration[configuration] = measured
        cur.execute("ROLLBACK TO SAVEPOINT benchmark_configuration")
        cur.execute("RELEASE SAVEPOINT benchmark_configuration")
    return metadata, summary, plans_by_configuration


def main():
    parser = argparse.ArgumentParser(description="Сравнить B-tree и BRIN на запросах к sensors_data.")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--mote-id", type=int, default=48)
    parser.add_argument("--short-start", type=datetime.fromisoformat, default="2004-03-01 10:00:00")
    parser.add_argument("--short-end", type=datetime.fromisoformat, default="2004-03-01 11:00:00")
    parser.add_argument("--wide-start", type=datetime.fromisoformat, default="2004-03-01 00:00:00")
    parser.add_argument("--wide-end", type=datetime.fromisoformat, default="2004-03-08 00:00:00")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs должен быть не меньше 1")
    if not 1 <= args.mote_id <= 55:
        parser.error("--mote-id должен быть в диапазоне от 1 до 55")
    if args.output_dir.exists():
        parser.error("--output-dir должен указывать на новый каталог")

    workloads = {}
    for name, start, end, extra in (
        ("sensor_readings", args.short_start, args.short_end, {"mote_id": args.mote_id}),
        ("all_sensor_readings", args.wide_start, args.wide_end, {}),
    ):
        if start.tzinfo is not None or end.tzinfo is not None or start >= end:
            parser.error(f"{name}: укажите период без часового пояса, начало раньше конца")
        parameters = {"start_at": str(start), "end_at": str(end), **extra}
        workloads[name] = (load_sql(f"queries/{name}.sql"), parameters)

    try:
        with closing(connect_database()) as conn:
            try:
                with conn.cursor() as cur:
                    metadata, summary, plans = run_experiment(cur, workloads, args.runs)
            finally:
                conn.rollback()

        args.output_dir.mkdir(parents=True)
        for name, data in (("metadata", metadata), ("plans", plans)):
            (args.output_dir / f"{name}.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        with (args.output_dir / "summary.csv").open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=list(summary[0]))
            writer.writeheader()
            writer.writerows(summary)
    except (OSError, ValueError, psycopg2.Error) as error:
        print(f"Ошибка эксперимента: {error}", file=sys.stderr)
        return 1

    print(f"Результаты эксперимента: {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
