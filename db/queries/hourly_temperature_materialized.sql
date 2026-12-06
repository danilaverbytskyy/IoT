SELECT bucket_start, mote_id, avg_temperature, min_temperature, max_temperature, measurement_count
FROM public.sensor_temperature_hourly
WHERE bucket_start >= :'start_at'::timestamp
  AND bucket_start < :'end_at'::timestamp
ORDER BY bucket_start, mote_id;
-- '2004-03-01 00:00:00' '2004-03-08 00:00:00' После обновления возвращает те же 8462 группы
