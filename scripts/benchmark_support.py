import os
from pathlib import Path
import re

import psycopg2


DB_DIR = Path(__file__).resolve().parents[1] / "db"
EXPLAIN = "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) "
PARAMETER = re.compile(r":'([a-z_]+)'")


def load_sql(path):
    query = (DB_DIR / path).read_text(encoding="utf-8")
    return PARAMETER.sub(r"%(\1)s", query)


def connect_database(**overrides):
    options = {
        "dbname": os.environ.get("PGDATABASE", "iot_db"),
        "user": os.environ.get("PGUSER", "postgres"),
        "password": os.environ.get("PGPASSWORD", "postgrespassword"),
        "host": os.environ.get("PGHOST", "localhost"),
        "port": os.environ.get("PGPORT", "5433"),
    }
    return psycopg2.connect(**(options | overrides))
