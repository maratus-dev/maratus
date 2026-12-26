SELECT turbine,
       count(*) AS intervals,
       count("Wind speed (m/s)") AS valid_readings,
       round(avg("Wind speed (m/s)"), 2) AS mean_wind_valid_ms,
       round(sum(coalesce("Wind speed (m/s)", 0)) / count(*), 2) AS mean_wind_zerofill_ms,
       round(avg("Wind speed (m/s)") - sum(coalesce("Wind speed (m/s)", 0)) / count(*), 2) AS zerofill_bias_ms
FROM read_parquet('{data}/turbine_data.parquet')
WHERE "# Date and time" >= TIMESTAMP '2021-08-09 00:00:00'
  AND "# Date and time" <  TIMESTAMP '2021-08-16 00:00:00'
GROUP BY turbine
ORDER BY turbine;
