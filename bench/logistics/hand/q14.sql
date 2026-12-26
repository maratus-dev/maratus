-- 2024: departure delay by the SCHEDULED local departure hour.
SELECT CAST(substr(CRSDepTime, 1, 2) AS INT) % 24 AS scheduled_hour,
       count(*) AS flown,
       round(count(*) FILTER (WHERE DepDel15 = 1) / count(DepDel15), 4) AS late15_departure_rate,
       round(avg(DepDelayMinutes), 2) AS avg_late_minutes
FROM read_parquet('{data}/flights_2024.parquet')
WHERE Cancelled = 0
GROUP BY 1
ORDER BY 1
