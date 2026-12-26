-- Monthly attendance 2018-19 by borough (pooled over student-days).
WITH a AS (
  SELECT date // 100 AS month, substr(school_dbn, 3, 1) AS b, present, absent
  FROM read_parquet('{data}/attendance_2018_2019.parquet')
)
SELECT month,
       round(100.0 * sum(present) FILTER (WHERE b = 'M') / sum(present + absent) FILTER (WHERE b = 'M'), 2) AS manhattan,
       round(100.0 * sum(present) FILTER (WHERE b = 'X') / sum(present + absent) FILTER (WHERE b = 'X'), 2) AS bronx,
       round(100.0 * sum(present) FILTER (WHERE b = 'K') / sum(present + absent) FILTER (WHERE b = 'K'), 2) AS brooklyn,
       round(100.0 * sum(present) FILTER (WHERE b = 'Q') / sum(present + absent) FILTER (WHERE b = 'Q'), 2) AS queens,
       round(100.0 * sum(present) FILTER (WHERE b = 'R') / sum(present + absent) FILTER (WHERE b = 'R'), 2) AS staten_island,
       round(100.0 * sum(present) / sum(present + absent), 2) AS city
FROM a GROUP BY month ORDER BY month
