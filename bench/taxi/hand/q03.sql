WITH t AS (
    SELECT extract(hour FROM tpep_pickup_datetime) AS h
    FROM read_parquet('{data}/yellow_trips.parquet')
    WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
      AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
),
by_hour AS (
    SELECT h, count(*) AS trips
    FROM t
    GROUP BY 1
),
total AS (
    SELECT count(*) AS n FROM t
)
SELECT b.h AS peak_hour,
       b.trips AS peak_trips,
       round(100.0 * b.trips / total.n, 2) AS peak_share_pct,
       (SELECT sum(trips) FROM by_hour WHERE h BETWEEN 17 AND 19) AS evening_17_19_trips,
       round(100.0 * (SELECT sum(trips) FROM by_hour WHERE h BETWEEN 17 AND 19) / total.n, 2) AS evening_share_pct
FROM by_hour b, total
ORDER BY b.trips DESC, b.h
LIMIT 1
