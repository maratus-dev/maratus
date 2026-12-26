SELECT payment_type,
       count(*) AS trips,
       round(sum(tip_amount), 2) AS total_tips,
       round(sum(fare_amount), 2) AS total_metered_fares,
       round(100.0 * sum(tip_amount) / sum(fare_amount), 2) AS tip_rate_pct,
       round(avg(tip_amount), 2) AS avg_tip_per_trip
FROM read_parquet('{data}/yellow_trips.parquet')
WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
  AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
  AND payment_type = 1
GROUP BY 1
ORDER BY 1
