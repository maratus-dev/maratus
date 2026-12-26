WITH m AS (
    SELECT date_trunc('month', tpep_pickup_datetime) AS mon,
           count(*) AS cnt,
           sum(total_amount) AS tot
    FROM read_parquet('{data}/yellow_trips.parquet')
    WHERE tpep_pickup_datetime >= TIMESTAMP '2025-11-01 00:00:00'
      AND tpep_pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
    GROUP BY 1
)
SELECT strftime(mon, '%Y-%m') AS month,
       cnt AS trips,
       round(tot, 2) AS net_rider_charges,
       round(tot / cnt, 2) AS avg_charge_per_trip
FROM m
ORDER BY mon
