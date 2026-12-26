WITH t AS (
    SELECT CASE WHEN PULocationID = 132 THEN 1 ELSE 0 END AS jfk_pickup,
           CASE WHEN RatecodeID = 2 THEN 1 ELSE 0 END AS flat_rate
    FROM read_parquet('{data}/yellow_trips.parquet')
    WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
      AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
)
SELECT count(*) FILTER (WHERE jfk_pickup = 1) AS jfk_pickups,
       count(*) FILTER (WHERE jfk_pickup = 1 AND flat_rate = 1) AS jfk_pickups_flat_rate,
       round(100.0 * count(*) FILTER (WHERE jfk_pickup = 1 AND flat_rate = 1)
             / count(*) FILTER (WHERE jfk_pickup = 1), 2) AS flat_rate_share_pct,
       count(*) FILTER (WHERE flat_rate = 1) AS all_flat_rate_trips,
       round(100.0 * count(*) FILTER (WHERE flat_rate = 1)
             / count(*) FILTER (WHERE jfk_pickup = 1), 2) AS all_flat_over_jfk_pickups_pct
FROM t
