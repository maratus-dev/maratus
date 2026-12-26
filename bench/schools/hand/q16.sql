-- Same pupils a year later: grade 3 math in 2018 -> grade 4 in 2019, schools with a published figure both times.
WITH r AS (
  SELECT geographic_division AS dbn, year, grade, number_tested AS n, try_cast(num_level_3_and_4 AS INTEGER) AS p
  FROM read_parquet('{data}/math_2013_2023.parquet')
  WHERE report_category = 'School' AND student_category = 'All Students' AND year IN (2018, 2019) AND grade IN ('3', '4')
),
m AS (
  SELECT a.dbn, a.n AS n3, a.p AS p3, b.n AS n4, b.p AS p4, c.n AS n4_prev, c.p AS p4_prev
  FROM r a JOIN r b ON b.dbn = a.dbn AND b.year = 2019 AND b.grade = '4' AND b.p IS NOT NULL
  LEFT JOIN r c ON c.dbn = a.dbn AND c.year = 2018 AND c.grade = '4' AND c.p IS NOT NULL
  WHERE a.year = 2018 AND a.grade = '3' AND a.p IS NOT NULL
)
SELECT CASE WHEN grouping(substr(dbn, 1, 2)) = 1 THEN 'CITY' ELSE substr(dbn, 1, 2) END AS district,
       count(*) AS schools, sum(n3) AS tested_g3_2018, sum(n4) AS tested_g4_2019,
       round(100.0 * sum(p3) / sum(n3), 2) AS g3_2018_pct, round(100.0 * sum(p4) / sum(n4), 2) AS g4_2019_pct,
       round(100.0 * sum(p4) / sum(n4) - 100.0 * sum(p3) / sum(n3), 2) AS cohort_change,
       round(100.0 * sum(p4) / sum(n4) - 100.0 * sum(p4_prev) / sum(n4_prev), 2) AS same_grade_change
FROM m GROUP BY GROUPING SETS ((substr(dbn, 1, 2)), ()) ORDER BY grouping(substr(dbn, 1, 2)), district
