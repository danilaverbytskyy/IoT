BEGIN;

CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS public.sensors_data (
    id SERIAL,
    datetime TIMESTAMP NOT NULL,
    epoch INT,
    mote_id SMALLINT CHECK (mote_id BETWEEN 1 AND 55),
    temperature REAL CHECK (temperature BETWEEN -60 AND 60),
    humidity REAL CHECK (humidity BETWEEN 0 AND 100),
    light REAL,
    voltage REAL,
    PRIMARY KEY (id, datetime)
);

LOCK TABLE public.sensors_data IN ACCESS EXCLUSIVE MODE;

-- A hypertable's primary key must include the partitioning column.
DO $$
DECLARE
    legacy_primary_key name;
BEGIN
    SELECT conname INTO legacy_primary_key
    FROM pg_constraint
    WHERE conrelid = 'public.sensors_data'::regclass
      AND contype = 'p'
      AND pg_get_constraintdef(oid) = 'PRIMARY KEY (id)';

    IF legacy_primary_key IS NOT NULL THEN
        EXECUTE format(
            'ALTER TABLE public.sensors_data DROP CONSTRAINT %I, ADD PRIMARY KEY (id, datetime)',
            legacy_primary_key
        );
    END IF;
END
$$;

SELECT create_hypertable(
    'public.sensors_data',
    'datetime',
    chunk_time_interval => INTERVAL '7 days',
    if_not_exists => TRUE,
    migrate_data => TRUE
);

SELECT
    pg_size_pretty(table_bytes) AS table_only,
    pg_size_pretty(index_bytes) AS indexes,
    pg_size_pretty(total_bytes) AS total
FROM hypertable_detailed_size('public.sensors_data');

COMMIT;
