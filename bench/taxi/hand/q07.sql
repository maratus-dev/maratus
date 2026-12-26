WITH t AS (
    SELECT PULocationID, DOLocationID
    FROM read_parquet('{data}/green_trips.parquet')
    WHERE lpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
      AND lpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
)
SELECT count(*) FILTER (WHERE PULocationID IN (1, 132, 138)) AS airport_pickups,
       count(*) FILTER (WHERE DOLocationID IN (1, 132, 138)) AS airport_dropoffs,
       count(*) FILTER (WHERE PULocationID IN (1, 132, 138) OR DOLocationID IN (1, 132, 138)) AS airport_touching_trips,
       count(*) FILTER (WHERE PULocationID IN (1, 132, 138) AND DOLocationID IN (1, 132, 138)) AS both_ends_at_airport
FROM t
