import argparse
from contextlib import closing
from datetime import datetime
from pathlib import Path
import sys

import matplotlib

matplotlib.use("Agg")

from matplotlib import dates, pyplot as plt
import pandas as pd
import psycopg2

from benchmark_support import connect_database, load_sql


BLUE = "#2357A5"
TEAL = "#107D69"
GRAY = "#65788F"
GRID = "#DCE4ED"
TEMPERATURE_COLUMNS = [
    "bucket_start", "mote_id", "avg_temperature", "min_temperature",
    "max_temperature", "measurement_count",
]


def read_temperature(start, end, mote_id):
    query = load_sql("queries/hourly_temperature_materialized.sql")
    with closing(connect_database()) as connection, connection.cursor() as cursor:
        cursor.execute(query, {"start_at": str(start), "end_at": str(end)})
        temperature = pd.DataFrame.from_records(cursor.fetchall(), columns=TEMPERATURE_COLUMNS)
    selected = temperature.loc[temperature["mote_id"] == mote_id].copy()
    if not selected["avg_temperature"].notna().any():
        raise ValueError(f"За этот период нет рассчитанных температур для датчика {mote_id}.")
    selected["bucket_start"] = pd.to_datetime(selected["bucket_start"])
    return selected


def draw_temperature(temperature, mote_id, destination):
    series = temperature.set_index("bucket_start").asfreq("h")
    fig, axis = plt.subplots(figsize=(11, 4), layout="constrained")
    axis.set_title(f"Температура по часам · датчик № {mote_id}", loc="left", weight="bold", pad=12)
    axis.fill_between(series.index, series["min_temperature"], series["max_temperature"],
                      color=BLUE, alpha=0.16, label="Минимум–максимум")
    axis.plot(series.index, series["avg_temperature"], color=BLUE, linewidth=1.6, label="Средняя")
    axis.set_ylabel("Температура, °C")
    locator = dates.AutoDateLocator()
    axis.xaxis.set_major_locator(locator)
    axis.xaxis.set_major_formatter(dates.ConciseDateFormatter(
        locator,
        formats=["%Y", "%m.%Y", "%d.%m", "%H:%M", "%H:%M", "%H:%M:%S"],
        zero_formats=["", "%m.%Y", "%d.%m", "%d.%m", "%H:%M", "%H:%M"],
        offset_formats=["", "%Y", "%Y", "%d.%m.%Y", "%d.%m.%Y", "%d.%m.%Y"],
    ))
    axis.yaxis.grid(color=GRID, linewidth=0.7)
    axis.spines[["top", "right"]].set_visible(False)
    axis.legend(frameon=False, loc="upper left", ncols=2)
    fig.savefig(destination, dpi=185)
    plt.close(fig)


def draw_timings(axis, values, labels, colors, title, *, log_scale=False):
    axis.set_title(title, loc="left", weight="bold", pad=12)
    axis.set_yticks(range(len(labels)), labels)
    axis.invert_yaxis()
    axis.set_axisbelow(True)
    axis.xaxis.grid(color=GRID, linewidth=0.7)
    axis.spines[["top", "right", "left"]].set_visible(False)
    axis.tick_params(axis="y", length=0)
    axis.set_xlabel("Время, мс · лог. шкала" if log_scale else "Время, мс")

    if log_scale:
        axis.set_xscale("log")
        axis.set_xlim(values["min_ms"].min() * 0.55, values["max_ms"].max() * 2.5)
    else:
        axis.set_xlim(0, values.get("max_ms", values["median_ms"]).max() * 1.37)

    for position, ((_, row), color) in enumerate(zip(values.iterrows(), colors)):
        value = row["median_ms"]
        if "min_ms" in row:
            axis.errorbar(value, position, xerr=[[value - row["min_ms"]], [row["max_ms"] - value]],
                          fmt="o", color=color, capsize=4, markersize=7, zorder=3)
        else:
            axis.barh(position, value, height=0.48, color=color)
        axis.annotate(f"{value:.2f}".replace(".", ","), (row.get("max_ms", value), position),
                      xytext=(8, 0), textcoords="offset points", va="center", color="#182A41")


def draw_indexes(summary, destination):
    variants = ["baseline", "btree", "brin"]
    labels = ["Базовая схема", "B-tree", "BRIN"]
    fig, axes = plt.subplots(1, 2, figsize=(11, 3.5), layout="constrained")
    fig.suptitle("Запросы с разными индексами · медиана и диапазон замеров",
                 weight="bold", fontsize=14)
    for axis, query, title in zip(axes, ["sensor_readings", "all_sensor_readings"],
                                  ["Один датчик", "Все датчики"]):
        values = summary.loc[summary["query"] == query].set_index("configuration").loc[variants]
        draw_timings(axis, values, labels, [GRAY, BLUE, TEAL], title)
    fig.savefig(destination, dpi=185)
    plt.close(fig)


def draw_aggregation(summary, refresh, destination):
    fig, axes = plt.subplots(1, 2, figsize=(11, 3.5), layout="constrained")
    fig.suptitle("Почасовая агрегация · время чтения и обновления", weight="bold", fontsize=14)
    reads = summary.set_index("method").loc[["raw_sql", "continuous_aggregate"]]
    draw_timings(axes[0], reads, ["SQL по исходным данным", "Continuous Aggregate"],
                 [GRAY, BLUE], "Чтение · медиана и диапазон", log_scale=True)
    updates = refresh.set_index("phase").loc[["initial", "incremental"]]
    draw_timings(axes[1], updates.rename(columns={"refresh_ms": "median_ms"}),
                 ["Первичное заполнение", "Следующая порция"], [GRAY, TEAL], "Обновление · один вызов")
    fig.savefig(destination, dpi=185)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description="Построить графики температур и замеров MVP.")
    parser.add_argument("--index-results", required=True, type=Path)
    parser.add_argument("--aggregate-results", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--mote-id", type=int, default=48)
    parser.add_argument("--start-at", type=datetime.fromisoformat, default="2004-03-01 00:00:00")
    parser.add_argument("--end-at", type=datetime.fromisoformat, default="2004-03-08 00:00:00")
    args = parser.parse_args()
    for bound in (args.start_at, args.end_at):
        if bound.tzinfo is not None or bound.minute or bound.second or bound.microsecond:
            parser.error("Границы периода должны совпадать с началом часа и задаваться без часового пояса")
    if args.start_at >= args.end_at or not 1 <= args.mote_id <= 55:
        parser.error("Укажите возрастающий период и номер датчика от 1 до 55")
    if args.output_dir.exists():
        parser.error("--output-dir должен указывать на новый каталог")

    try:
        index_summary = pd.read_csv(args.index_results / "summary.csv")
        aggregate_summary = pd.read_csv(args.aggregate_results / "summary.csv")
        refresh = pd.read_csv(args.aggregate_results / "refresh.csv")
        temperature = read_temperature(args.start_at, args.end_at, args.mote_id)

        args.output_dir.mkdir(parents=True)
        temperature.to_csv(args.output_dir / "hourly_temperature.csv", index=False)
        draw_temperature(temperature, args.mote_id, args.output_dir / "temperature_series.png")
        draw_indexes(index_summary, args.output_dir / "index_comparison.png")
        draw_aggregation(aggregate_summary, refresh, args.output_dir / "aggregate_comparison.png")
    except (OSError, KeyError, ValueError, psycopg2.Error) as error:
        print(f"Ошибка построения графиков: {error}", file=sys.stderr)
        return 1

    print(f"Графики и данные температур: {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
