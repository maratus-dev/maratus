WITH blocks AS (
  SELECT time_bucket(INTERVAL '30 minutes', "# Date and time") AS block_start,
         strftime(time_bucket(INTERVAL '30 minutes', "# Date and time"), '%Y-%m') AS month,
         max("Grid Meter Energy Export (kWh)") * count(*) AS block_kwh,
         count(*) AS n_rows
  FROM read_parquet('{data}/grid_meter.parquet')
  WHERE "# Date and time" >= TIMESTAMP '2019-01-01 00:00:00'
    AND "# Date and time" <  TIMESTAMP '2019-10-01 00:00:00'
  GROUP BY 1, 2
),
m AS (
  SELECT month, sum(block_kwh) AS meter_kwh
  FROM blocks
  GROUP BY month
),
t AS (
  SELECT strftime("# Date and time", '%Y-%m') AS month,
         sum("Energy Export (kWh)") AS turbine_kwh
  FROM read_parquet('{data}/turbine_data.parquet')
  WHERE "# Date and time" >= TIMESTAMP '2019-01-01 00:00:00'
    AND "# Date and time" <  TIMESTAMP '2019-10-01 00:00:00'
  GROUP BY 1
),
per AS (
  SELECT m.month, m.meter_kwh, t.turbine_kwh
  FROM m JOIN t USING (month)
)
SELECT month,
       round(meter_kwh, 1) AS meter_kwh,
       round(turbine_kwh, 1) AS turbine_kwh,
       round(meter_kwh - turbine_kwh, 1) AS meter_minus_turbine_kwh,
       round(100 * (meter_kwh - turbine_kwh) / turbine_kwh, 4) AS diff_pct
FROM per
UNION ALL
SELECT 'total' AS month,
       round(sum(meter_kwh), 1) AS meter_kwh,
       round(sum(turbine_kwh), 1) AS turbine_kwh,
       round(sum(meter_kwh - turbine_kwh), 1) AS meter_minus_turbine_kwh,
       round(100 * sum(meter_kwh - turbine_kwh) / sum(turbine_kwh), 4) AS diff_pct
FROM per
ORDER BY month;
