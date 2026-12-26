WITH valid AS (
    SELECT trip_distance,
           date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) AS dur_s
    FROM read_parquet('{data}/yellow_trips.parquet')
    WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
      AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
      AND trip_distance > 0
      AND trip_distance <= 100
      AND date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) > 0
      AND date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) <= 21600
),
agg AS (
    SELECT count(*) AS valid_trips,
           sum(trip_distance) AS miles,
           sum(dur_s) AS secs,
           avg(trip_distance * 3600.0 / dur_s) AS mean_speed
    FROM valid
)
SELECT valid_trips,
       round(miles, 1) AS total_miles,
       round(secs / 3600.0, 1) AS total_hours,
       round(miles / (secs / 3600.0), 2) AS weighted_speed_mph,
       round(mean_speed, 2) AS mean_trip_speed_mph
FROM agg
