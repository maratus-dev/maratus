-- Attendance on Thu 2019-01-31 by borough, against Thu 2019-01-24. Rate = present / (present + absent).
WITH a AS (
  SELECT date, school_dbn, enrolled, present, absent, substr(school_dbn, 3, 1) AS b
  FROM read_parquet('{data}/attendance_2018_2019.parquet') WHERE date IN (20190124, 20190131)
)
SELECT CASE WHEN grouping(b) = 1 THEN 'CITY' ELSE b END AS borough,
       count(*) FILTER (WHERE date = 20190131) AS schools_reporting,
       sum(enrolled) FILTER (WHERE date = 20190131) AS register,
       round(100.0 * sum(present) FILTER (WHERE date = 20190131) / sum(present + absent) FILTER (WHERE date = 20190131), 2) AS rate_day,
       round(100.0 * sum(present) FILTER (WHERE date = 20190124) / sum(present + absent) FILTER (WHERE date = 20190124), 2) AS rate_week_before,
       round(100.0 * sum(present) FILTER (WHERE date = 20190131) / sum(present + absent) FILTER (WHERE date = 20190131)
           - 100.0 * sum(present) FILTER (WHERE date = 20190124) / sum(present + absent) FILTER (WHERE date = 20190124), 2) AS change_points
FROM a GROUP BY GROUPING SETS ((b), ()) ORDER BY grouping(b), borough
