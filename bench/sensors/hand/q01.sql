WITH per AS (
  SELECT td.turbine,
         sum(td."Energy Export (kWh)") AS energy_kwh,
         sum(td."Energy Export (kWh)") / (t."Rated power (kW)" * 24.0) AS capacity_factor
  FROM read_parquet('{data}/turbine_data.parquet') td
  JOIN read_parquet('{data}/turbines.parquet') t ON t.Title = td.turbine
  WHERE td."# Date and time" >= TIMESTAMP '2022-03-15 00:00:00'
    AND td."# Date and time" <  TIMESTAMP '2022-03-16 00:00:00'
  GROUP BY td.turbine, t."Rated power (kW)"
),
farm AS (
  SELECT 'Kelmarsh farm' AS turbine,
         sum(energy_kwh) AS energy_kwh,
         sum(energy_kwh) / ((SELECT sum("Rated power (kW)") FROM read_parquet('{data}/turbines.parquet')) * 24.0) AS capacity_factor
  FROM per
)
SELECT turbine, round(energy_kwh, 1) AS energy_kwh, round(capacity_factor, 4) AS capacity_factor
FROM (SELECT * FROM per UNION ALL SELECT * FROM farm)
ORDER BY turbine;
