CALL refresh_continuous_aggregate(
    'public.sensor_temperature_hourly',
    :'start_at'::timestamp,
    :'end_at'::timestamp
);
-- '2004-03-01 00:00:00' '2004-03-08 00:00:00' Заполняет представление за неделю