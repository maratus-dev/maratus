WITH t AS (
    SELECT 'yellow' AS service, cbd_congestion_fee AS fee
    FROM read_parquet('{data}/yellow_trips.parquet')
    WHERE tpep_pickup_datetime >= TIMESTAMP '2025-12-01 00:00:00'
      AND tpep_pickup_datetime < TIMESTAMP '2026-01-01 00:00:00'
    UNION ALL
    SELECT 'green', cbd_congestion_fee
    FROM read_parquet('{data}/green_trips.parquet')
    WHERE lpep_pickup_datetime >= TIMESTAMP '2025-12-01 00:00:00'
      AND lpep_pickup_datetime < TIMESTAMP '2026-01-01 00:00:00'
    UNION ALL
    SELECT 'fhvhv', cbd_congestion_fee
    FROM read_parquet('{data}/fhvhv_trips.parquet')
    WHERE pickup_datetime >= TIMESTAMP '2025-12-01 00:00:00'
      AND pickup_datetime < TIMESTAMP '2026-01-01 00:00:00'
)
SELECT coalesce(service, 'all') AS service,
       count(*) FILTER (WHERE fee > 0) AS trips_paying_fee,
       count(*) FILTER (WHERE fee < 0) AS negative_fee_rows,
       round(sum(fee), 2) AS net_fee_revenue,
       round(avg(fee) FILTER (WHERE fee > 0), 2) AS fee_per_paying_trip
FROM t
GROUP BY ROLLUP(service)
ORDER BY CASE WHEN service IS NULL THEN 4
              WHEN service = 'yellow' THEN 1
              WHEN service = 'green' THEN 2
              ELSE 3 END
