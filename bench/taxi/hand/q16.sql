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
),
per_service AS (
    SELECT service,
           count(*) FILTER (WHERE fee > 0) AS trips_paying_fee,
           count(*) FILTER (WHERE fee < 0) AS negative_fee_rows,
           sum(fee) AS net_fee,
           avg(fee) FILTER (WHERE fee > 0) AS avg_positive_fee
    FROM t
    GROUP BY service
),
total AS (
    SELECT 'all' AS service,
           count(*) FILTER (WHERE fee > 0) AS trips_paying_fee,
           count(*) FILTER (WHERE fee < 0) AS negative_fee_rows,
           sum(fee) AS net_fee,
           avg(fee) FILTER (WHERE fee > 0) AS avg_positive_fee
    FROM t
),
u AS (
    SELECT * FROM per_service
    UNION ALL
    SELECT * FROM total
)
SELECT service,
       trips_paying_fee,
       negative_fee_rows,
       round(net_fee, 2) AS net_fee_revenue,
       round(avg_positive_fee, 2) AS fee_per_paying_trip
FROM u
ORDER BY CASE service WHEN 'yellow' THEN 1 WHEN 'green' THEN 2 WHEN 'fhvhv' THEN 3 ELSE 4 END
