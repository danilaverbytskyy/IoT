from contextlib import contextmanager
import os
from pathlib import Path
import re
from uuid import uuid4

import psycopg2
from psycopg2 import sql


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


@contextmanager
def temporary_database(admin, prefix):
    name = f"{prefix}_{uuid4().hex[:12]}"
    identifier = sql.Identifier(name)
    with admin.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(identifier))
        try:
            # Telemetry can keep a disposable database open after the client exits.
            cursor.execute(sql.SQL("ALTER DATABASE {} SET timescaledb.telemetry_level = 'off'").format(identifier))
            yield name
        finally:
            cursor.execute(sql.SQL("DROP DATABASE {}").format(identifier))
