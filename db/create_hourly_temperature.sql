CREATE MATERIALIZED VIEW IF NOT EXISTS public.sensor_temperature_hourly
WITH (timescaledb.continuous, timescaledb.materialized_only = true) AS
SELECT
    time_bucket(INTERVAL '1 hour', datetime) AS bucket_start,
    mote_id,
    AVG(temperature) AS avg_temperature,
    MIN(temperature) AS min_temperature,
    MAX(temperature) AS max_temperature,
    COUNT(temperature) AS measurement_count
FROM public.sensors_data
GROUP BY bucket_start, mote_id
WITH NO DATA;
