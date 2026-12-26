SELECT payment_type,
       count(*) AS trips,
       round(100.0 * count(*) / sum(count(*)) OVER (), 2) AS share_pct,
       round(avg(total_amount), 2) AS avg_total_amount,
       round(avg(tip_amount), 2) AS avg_tip
FROM read_parquet('{data}/yellow_trips.parquet')
WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
  AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
GROUP BY 1
ORDER BY 1
