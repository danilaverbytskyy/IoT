SELECT datetime, epoch, mote_id, temperature, humidity, light, voltage
FROM public.sensors_data
WHERE mote_id = :'mote_id'::smallint
  AND datetime >= :'start_at'::timestamp
  AND datetime < :'end_at'::timestamp
ORDER BY datetime, id;
-- 48 '2004-03-01 10:00:00' '2004-03-01 11:00:00' 105 строк
