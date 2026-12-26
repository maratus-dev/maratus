-- District 9 schools under 80% on Thu 2019-03-14.
WITH n AS (SELECT dbn, school_name FROM read_parquet('{data}/demographics_2017_2022.parquet') WHERE year = '2018-19')
SELECT a.school_dbn AS dbn, n.school_name, a.enrolled, a.present, a.absent, a.released,
       round(100.0 * a.present / (a.present + a.absent), 1) AS rate
FROM read_parquet('{data}/attendance_2018_2019.parquet') a LEFT JOIN n ON n.dbn = a.school_dbn
WHERE a.date = 20190314 AND substr(a.school_dbn, 1, 2) = '09' AND a.present + a.absent > 0
  AND 1.0 * a.present / (a.present + a.absent) < 0.80
ORDER BY rate, dbn
