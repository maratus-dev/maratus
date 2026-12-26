WITH t AS (
    SELECT pickup_datetime,
           dropoff_datetime,
           trip_time,
           date_diff('second', pickup_datetime, dropoff_datetime) AS wall_s
    FROM read_parquet('{data}/fhvhv_trips.parquet')
    WHERE pickup_datetime >= TIMESTAMP '2026-03-08 00:00:00'
      AND pickup_datetime < TIMESTAMP '2026-03-09 00:00:00'
),
crossing AS (
    SELECT *
    FROM t
    WHERE pickup_datetime < TIMESTAMP '2026-03-08 02:00:00'
      AND dropoff_datetime >= TIMESTAMP '2026-03-08 03:00:00'
)
SELECT count(*) AS crossing_trips,
       round(sum(wall_s) / 3600.0, 1) AS wall_clock_hours,
       round(sum(trip_time) / 3600.0, 1) AS trip_time_hours,
       round(sum(wall_s - trip_time) / 3600.0, 1) AS overstated_hours,
       (SELECT count(*) FROM t
        WHERE pickup_datetime >= TIMESTAMP '2026-03-08 02:00:00'
          AND pickup_datetime < TIMESTAMP '2026-03-08 03:00:00') AS pickups_in_skipped_hour
FROM crossing
