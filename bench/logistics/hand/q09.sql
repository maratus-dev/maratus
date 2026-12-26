-- Month by month, 2024 against 2023: completion factor and on-time arrival.
WITH m AS (
  SELECT Year, Month,
         count(*) AS scheduled,
         1.0 - count(*) FILTER (WHERE Cancelled = 1) / count(*) AS completion,
         count(*) FILTER (WHERE ArrDel15 = 0) / count(*) AS ontime
  FROM read_parquet('{data}/flights_20*.parquet')
  GROUP BY 1, 2
)
SELECT b.Month AS month,
       a.scheduled AS scheduled_2023, b.scheduled AS scheduled_2024,
       round(a.completion, 4) AS completion_2023, round(b.completion, 4) AS completion_2024,
       round(a.ontime, 4) AS ontime_2023, round(b.ontime, 4) AS ontime_2024,
       round(100 * (b.ontime - a.ontime), 2) AS ontime_change_points
FROM m AS a JOIN m AS b ON a.Month = b.Month AND a.Year = 2023 AND b.Year = 2024
ORDER BY 1
