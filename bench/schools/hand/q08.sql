-- 20 community-district schools with the lowest 2018-19 attendance (register 100+ on average, 150+ days reported).
WITH s AS (
  SELECT school_dbn AS dbn, count(*) AS days, avg(enrolled) AS avg_register, sum(present) AS p, sum(present + absent) AS pa
  FROM read_parquet('{data}/attendance_2018_2019.parquet')
  WHERE substr(school_dbn, 1, 2) <= '32' GROUP BY school_dbn
),
n AS (SELECT dbn, school_name FROM read_parquet('{data}/demographics_2017_2022.parquet') WHERE year = '2018-19')
SELECT s.dbn, n.school_name, s.days, round(s.avg_register, 0) AS avg_register, round(100.0 * s.p / s.pa, 2) AS rate
FROM s LEFT JOIN n USING (dbn)
WHERE s.days >= 150 AND s.avg_register >= 100
ORDER BY 1.0 * s.p / s.pa, s.dbn LIMIT 20
