WITH t AS (
    SELECT 'yellow' AS service, tpep_pickup_datetime AS pu, tpep_dropoff_datetime AS dof
    FROM read_parquet('{data}/yellow_trips.parquet')
    UNION ALL
    SELECT 'green', lpep_pickup_datetime, lpep_dropoff_datetime
    FROM read_parquet('{data}/green_trips.parquet')
    UNION ALL
    SELECT 'fhvhv', pickup_datetime, dropoff_datetime
    FROM read_parquet('{data}/fhvhv_trips.parquet')
)
SELECT service,
       count(*) FILTER (WHERE CAST(pu AS DATE) = DATE '2025-12-31'
                          AND CAST(dof AS DATE) = DATE '2026-01-01') AS crossing_midnight_nye,
       count(*) FILTER (WHERE CAST(pu AS DATE) = DATE '2025-12-31'
                          AND extract(hour FROM pu) = 23) AS pickups_23h_dec31,
       count(*) FILTER (WHERE CAST(pu AS DATE) = DATE '2026-01-01') AS pickups_jan1
FROM t
WHERE pu >= TIMESTAMP '2025-11-01 00:00:00'
  AND pu < TIMESTAMP '2026-04-01 00:00:00'
GROUP BY 1
ORDER BY CASE service WHEN 'yellow' THEN 1 WHEN 'green' THEN 2 ELSE 3 END
