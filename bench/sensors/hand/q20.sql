WITH td AS (
  SELECT turbine,
         sum("Energy Export (kWh)") AS e,
         sum("Power (kW)") * 10 / 60.0 AS ep,
         count(*) FILTER (WHERE "Energy Export (kWh)" > 342) AS n_hi,
         sum(CASE WHEN "Energy Export (kWh)" > 342 THEN "Energy Export (kWh)" ELSE 0 END) AS e_hi
  FROM read_parquet('{data}/turbine_data.parquet')
  WHERE "# Date and time" >= TIMESTAMP '2022-01-01 00:00:00'
    AND "# Date and time" <  TIMESTAMP '2023-01-01 00:00:00'
  GROUP BY turbine
),
c AS (
  SELECT turbine,
         max(CASE WHEN "# Date and time" = TIMESTAMP '2022-12-31 23:50:00'
                  THEN "Energy Export counter (kWh)" END) -
         max(CASE WHEN "# Date and time" = TIMESTAMP '2021-12-31 23:50:00'
                  THEN "Energy Export counter (kWh)" END) AS counter_diff
  FROM read_parquet('{data}/turbine_data.parquet')
  WHERE "# Date and time" >= TIMESTAMP '2021-12-31 23:50:00'
    AND "# Date and time" <= TIMESTAMP '2022-12-31 23:50:00'
  GROUP BY turbine
)
SELECT td.turbine,
       round(td.e, 1) AS interval_export_kwh,
       round(c.counter_diff, 1) AS counter_difference_kwh,
       round(td.e - c.counter_diff, 1) AS export_minus_counter_kwh,
       round(td.ep, 1) AS power_integral_kwh,
       round(td.ep - td.e, 1) AS power_minus_export_kwh,
       round(100 * (td.ep - td.e) / td.e, 3) AS power_diff_pct,
       td.n_hi AS rows_over_342,
       round(td.e_hi, 1) AS kwh_reported_over_342
FROM td JOIN c USING (turbine)
ORDER BY td.turbine;
