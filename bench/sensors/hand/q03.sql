SELECT turbine,
       count(*) AS intervals,
       count(*) FILTER (WHERE "Data Availability" = 0) AS missing_intervals,
       round(count(*) FILTER (WHERE "Data Availability" = 0) * 10 / 60.0, 2) AS missing_hours,
       round(avg("Data Availability"), 4) AS data_availability
FROM read_parquet('{data}/turbine_data.parquet')
WHERE "# Date and time" >= TIMESTAMP '2021-08-12 00:00:00'
  AND "# Date and time" <  TIMESTAMP '2021-08-13 00:00:00'
GROUP BY turbine
ORDER BY turbine;
