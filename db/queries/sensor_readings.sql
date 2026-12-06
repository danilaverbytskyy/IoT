SELECT datetime, epoch, mote_id, temperature, humidity, light, voltage
FROM public.sensors_data
WHERE mote_id = :'mote_id'::smallint
  AND datetime >= :'start_at'::timestamp
  AND datetime < :'end_at'::timestamp
ORDER BY datetime, id;
