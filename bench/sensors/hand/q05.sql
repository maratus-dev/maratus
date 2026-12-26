SELECT turbine,
       count(*) AS intervals,
       count(*) FILTER (WHERE "Wind speed (m/s)" IS NULL) AS missing_wind,
       count(*) FILTER (WHERE "Power (kW)" IS NULL) AS missing_power,
       round(avg("Wind speed (m/s)"), 2) AS mean_wind_valid_ms,
       round(avg(coalesce("Wind speed (m/s)", 0)), 2) AS mean_wind_zerofill_ms,
       round(avg("Power (kW)"), 1) AS mean_power_valid_kw,
       round(avg(coalesce("Power (kW)", 0)), 1) AS mean_power_zerofill_kw
FROM read_parquet('{data}/turbine_data.parquet')
WHERE "# Date and time" >= TIMESTAMP '2022-09-08 00:00:00'
  AND "# Date and time" <  TIMESTAMP '2022-09-09 00:00:00'
GROUP BY turbine
ORDER BY turbine;
