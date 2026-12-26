SELECT 1 AS payment_type,
       count(*) FILTER (WHERE payment_type = 1) AS trips,
       round(sum(tip_amount) FILTER (WHERE payment_type = 1), 2) AS total_tips,
       round(sum(fare_amount) FILTER (WHERE payment_type = 1), 2) AS total_metered_fares,
       round(100.0 * sum(tip_amount) FILTER (WHERE payment_type = 1)
             / sum(fare_amount) FILTER (WHERE payment_type = 1), 2) AS tip_rate_pct,
       round(avg(tip_amount) FILTER (WHERE payment_type = 1), 2) AS avg_tip_per_trip
FROM read_parquet('{data}/yellow_trips.parquet')
WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
  AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
