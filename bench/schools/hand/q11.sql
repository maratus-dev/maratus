-- Shares of students in poverty, English learners, with disabilities, 2021-22. "Above 95%" poverty: bounds 95% and 100%.
WITH d AS (
  SELECT substr(dbn, 1, 2) AS district, total_enrollment AS n, english_language_learners AS ell, students_with_disabilities AS swd,
         try_cast(replace(poverty, ',', '') AS INTEGER) AS pov, poverty
  FROM read_parquet('{data}/demographics_2017_2022.parquet') WHERE year = '2021-22'
)
SELECT CASE WHEN grouping(district) = 1 THEN 'CITY' ELSE district END AS district, sum(n) AS students,
       count(*) FILTER (WHERE pov IS NULL) AS schools_poverty_above_95,
       round(100.0 * sum(coalesce(pov, 0.95 * n)) / sum(n), 2) AS poverty_low_pct,
       round(100.0 * sum(coalesce(pov, n)) / sum(n), 2) AS poverty_high_pct,
       round(100.0 * sum(ell) / sum(n), 2) AS ell_pct, round(100.0 * sum(swd) / sum(n), 2) AS swd_pct
FROM d GROUP BY GROUPING SETS ((district), ()) ORDER BY grouping(d.district), 1
