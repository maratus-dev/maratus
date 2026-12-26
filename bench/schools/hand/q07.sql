-- Day of week, 2018-19; only days on which at least 1,400 schools reported (full school days).
WITH d AS (
  SELECT date, sum(present) AS p, sum(present + absent) AS pa, count(*) AS schools
  FROM read_parquet('{data}/attendance_2018_2019.parquet') GROUP BY date HAVING count(*) >= 1400
)
SELECT isodow(strptime(date::VARCHAR, '%Y%m%d')) AS weekday_no, dayname(strptime(date::VARCHAR, '%Y%m%d')) AS weekday,
       count(*) AS days, round(100.0 * sum(p) / sum(pa), 2) AS rate,
       round(100.0 * min(1.0 * p / pa), 2) AS worst_day, round(100.0 * max(1.0 * p / pa), 2) AS best_day
FROM d GROUP BY ALL ORDER BY weekday_no
