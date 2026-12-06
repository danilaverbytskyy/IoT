CALL refresh_continuous_aggregate(
    'public.sensor_temperature_hourly',
    :'start_at'::timestamp,
    :'end_at'::timestamp
);
