WITH y AS (
    SELECT strftime(tpep_pickup_datetime, '%Y-%m') AS month, count(*) AS n
    FROM read_parquet('{data}/yellow_trips.parquet')
    WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
      AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
    GROUP BY 1
),
g AS (
    SELECT strftime(lpep_pickup_datetime, '%Y-%m') AS month, count(*) AS n
    FROM read_parquet('{data}/green_trips.parquet')
    WHERE lpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
      AND lpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
    GROUP BY 1
),
h AS (
    SELECT strftime(pickup_datetime, '%Y-%m') AS month, count(*) AS n
    FROM read_parquet('{data}/fhvhv_trips.parquet')
    WHERE pickup_datetime >= TIMESTAMP '2025-12-01 00:00:00'
      AND pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
    GROUP BY 1
),
m AS (
    SELECT coalesce(y.month, g.month, h.month) AS month,
           coalesce(y.n, 0) AS y_n,
           coalesce(g.n, 0) AS g_n,
           coalesce(h.n, 0) AS h_n
    FROM y
    FULL OUTER JOIN g ON g.month = y.month
    FULL OUTER JOIN h ON h.month = coalesce(y.month, g.month)
),
complete AS (
    SELECT month, y_n + g_n + h_n AS total_trips, h_n AS fhvhv_trips
    FROM m
    WHERE y_n > 0 AND g_n > 0 AND h_n > 0
),
u AS (
    SELECT month, total_trips, fhvhv_trips FROM complete
    UNION ALL
    SELECT 'three complete months', sum(total_trips), sum(fhvhv_trips) FROM complete
)
SELECT month,
       total_trips,
       fhvhv_trips,
       round(100.0 * fhvhv_trips / total_trips, 2) AS fhvhv_share_pct
FROM u
ORDER BY month
