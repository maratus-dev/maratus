SELECT turbine,
       count(*) FILTER (WHERE "Power (kW)" < 0) AS negative_power_intervals,
       round(sum(CASE WHEN "Power (kW)" < 0 THEN "Power (kW)" ELSE 0 END) * 10 / 60.0, 2) AS negative_power_kwh,
       round(sum("Energy Import (kWh)"), 2) AS metered_import_kwh
FROM read_parquet('{data}/turbine_data.parquet')
WHERE "# Date and time" >= TIMESTAMP '2022-03-14 00:00:00'
  AND "# Date and time" <  TIMESTAMP '2022-03-21 00:00:00'
GROUP BY turbine
ORDER BY turbine;
