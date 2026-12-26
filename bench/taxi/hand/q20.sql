WITH t AS (
    SELECT strftime(tpep_pickup_datetime, '%Y-%m') AS month, 'yellow' AS service
    FROM read_parquet('{data}/yellow_trips.parquet')
    WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
      AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
    UNION ALL
    SELECT strftime(lpep_pickup_datetime, '%Y-%m'), 'green'
    FROM read_parquet('{data}/green_trips.parquet')
    WHERE lpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
      AND lpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
    UNION ALL
    SELECT strftime(pickup_datetime, '%Y-%m'), 'fhvhv'
    FROM read_parquet('{data}/fhvhv_trips.parquet')
    WHERE pickup_datetime >= TIMESTAMP '2025-12-01 00:00:00'
      AND pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
),
m AS (
    SELECT month,
           count(*) AS total_trips,
           count(*) FILTER (WHERE service = 'fhvhv') AS fhvhv_trips,
           count(DISTINCT service) AS services_present
    FROM t
    GROUP BY 1
)
SELECT month,
       total_trips,
       fhvhv_trips,
       round(100.0 * fhvhv_trips / total_trips, 2) AS fhvhv_share_pct
FROM m
WHERE services_present = 3
UNION ALL
SELECT 'three complete months',
       sum(total_trips),
       sum(fhvhv_trips),
       round(100.0 * sum(fhvhv_trips) / sum(total_trips), 2)
FROM m
WHERE services_present = 3
ORDER BY month
