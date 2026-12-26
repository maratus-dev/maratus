-- Origin airports with 100+ scheduled departures on 2024-07-16, ranked by departures cancelled or 15+ minutes late.
SELECT Origin AS origin,
       count(*) AS scheduled_departures,
       count(*) FILTER (WHERE Cancelled = 1) AS cancelled,
       count(*) FILTER (WHERE Cancelled = 0 AND DepDel15 = 1) AS departed_late15,
       round(count(*) FILTER (WHERE Cancelled = 1 OR DepDel15 = 1) / count(*), 4) AS disrupted_rate
FROM read_parquet('{data}/flights_2024.parquet')
WHERE FlightDate = DATE '2024-07-16'
GROUP BY 1
HAVING count(*) >= 100
ORDER BY disrupted_rate DESC, origin
LIMIT 10
