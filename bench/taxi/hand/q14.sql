SELECT count(*) AS trips,
       count(*) FILTER (WHERE passenger_count > 0) AS trips_with_positive_count,
       round(avg(passenger_count) FILTER (WHERE passenger_count > 0), 3) AS avg_passengers_positive,
       count(*) FILTER (WHERE passenger_count IS NULL OR passenger_count = 0) AS missing_or_zero_count,
       round(100.0 * count(*) FILTER (WHERE passenger_count IS NULL OR passenger_count = 0) / count(*), 2) AS missing_or_zero_share_pct,
       round(avg(coalesce(passenger_count, 0)), 3) AS avg_if_missing_treated_as_zero
FROM read_parquet('{data}/yellow_trips.parquet')
WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
  AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
