SELECT datetime, epoch, mote_id, temperature, humidity, light, voltage
FROM public.sensors_data
WHERE datetime >= :'start_at'::timestamp
  AND datetime < :'end_at'::timestamp
ORDER BY datetime, mote_id, id;
