SELECT strftime(tpep_pickup_datetime, '%Y-%m') AS month,
       count(*) AS trips,
       round(sum(total_amount), 2) AS net_rider_charges,
       round(avg(total_amount), 2) AS avg_charge_per_trip
FROM read_parquet('{data}/yellow_trips.parquet')
WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
  AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
GROUP BY 1
ORDER BY 1
