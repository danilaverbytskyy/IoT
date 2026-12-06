SELECT
    time_bucket(INTERVAL '1 hour', datetime) AS bucket_start,
    mote_id,
    AVG(temperature) AS avg_temperature,
    MIN(temperature) AS min_temperature,
    MAX(temperature) AS max_temperature,
    COUNT(temperature) AS measurement_count
FROM public.sensors_data
WHERE datetime >= :'start_at'::timestamp
  AND datetime < :'end_at'::timestamp
GROUP BY bucket_start, mote_id
ORDER BY bucket_start, mote_id;
