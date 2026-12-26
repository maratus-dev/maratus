WITH t AS (
    SELECT trip_distance,
           date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) AS dur_s
    FROM read_parquet('{data}/yellow_trips.parquet')
    WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
      AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
)
SELECT count(*) AS valid_trips,
       round(avg(trip_distance), 3) AS avg_distance_mi,
       round(avg(dur_s) / 60.0, 2) AS avg_duration_min
FROM t
WHERE trip_distance > 0
  AND trip_distance <= 100
  AND dur_s > 0
  AND dur_s <= 21600
