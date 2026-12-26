-- The 10 busiest directional routes of 2024.
SELECT Origin AS origin, Dest AS dest,
       count(*) AS scheduled,
       round(count(*) FILTER (WHERE ArrDel15 = 0) / count(*), 4) AS ontime_rate,
       round(avg(ArrDelayMinutes), 2) AS avg_late_minutes,
       round(avg(ArrDelay), 2) AS avg_signed_delay,
       round(count(*) FILTER (WHERE Cancelled = 1) / count(*), 4) AS cancel_rate
FROM read_parquet('{data}/flights_2024.parquet')
GROUP BY 1, 2
ORDER BY scheduled DESC, origin, dest
LIMIT 10
