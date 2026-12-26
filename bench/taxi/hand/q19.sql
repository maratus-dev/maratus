WITH t AS (
    SELECT trip_distance,
           date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) AS dur_s
    FROM read_parquet('{data}/yellow_trips.parquet')
    WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
      AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
      AND trip_distance > 0
      AND trip_distance <= 100
      AND date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) > 0
      AND date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) <= 21600
)
SELECT count(*) AS valid_trips,
       round(sum(trip_distance), 1) AS total_miles,
       round(sum(dur_s) / 3600.0, 1) AS total_hours,
       round(sum(trip_distance) / (sum(dur_s) / 3600.0), 2) AS weighted_speed_mph,
       round(avg(trip_distance / (dur_s / 3600.0)), 2) AS mean_trip_speed_mph
FROM t
