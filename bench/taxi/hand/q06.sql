WITH do_counts AS (
    SELECT DOLocationID AS loc, count(*) AS trips
    FROM read_parquet('{data}/fhvhv_trips.parquet')
    WHERE pickup_datetime >= TIMESTAMP '2025-12-01 00:00:00'
      AND pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
      AND DOLocationID NOT IN (264, 265)
    GROUP BY 1
)
SELECT d.loc AS location_id,
       z.Borough AS borough,
       z.Zone AS zone,
       d.trips AS dropoffs
FROM do_counts d
JOIN read_parquet('{data}/taxi_zone.parquet') z
  ON z.LocationID = d.loc
WHERE z.Borough IN ('Manhattan', 'Bronx', 'Brooklyn', 'Queens', 'Staten Island')
ORDER BY d.trips DESC, d.loc
LIMIT 5
