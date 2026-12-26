WITH per AS (
  SELECT td.turbine,
         sum(td."Energy Export (kWh)") AS actual,
         sum(td."Energy Budget - Default (kWh)") AS budget,
         sum(td."Energy Export (kWh)") / (t."Rated power (kW)" * 168.0) AS cf
  FROM read_parquet('{data}/turbine_data.parquet') td
  JOIN read_parquet('{data}/turbines.parquet') t ON t.Title = td.turbine
  WHERE td."# Date and time" >= TIMESTAMP '2022-03-14 00:00:00'
    AND td."# Date and time" <  TIMESTAMP '2022-03-21 00:00:00'
  GROUP BY td.turbine, t."Rated power (kW)"
),
farm AS (
  SELECT 'Kelmarsh farm' AS turbine,
         sum(actual) AS actual,
         sum(budget) AS budget,
         sum(actual) / ((SELECT sum("Rated power (kW)") FROM read_parquet('{data}/turbines.parquet')) * 168.0) AS cf
  FROM per
),
all_rows AS (
  SELECT * FROM per UNION ALL SELECT * FROM farm
)
SELECT turbine,
       round(actual, 1) AS actual_kwh,
       round(budget, 1) AS budget_kwh,
       round(actual - budget, 1) AS variance_kwh,
       round(100 * (actual / budget - 1), 2) AS variance_pct,
       round(cf, 4) AS capacity_factor
FROM all_rows
ORDER BY turbine;
