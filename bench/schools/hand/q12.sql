-- Grades 3-8 proficiency (levels 3+4) by community district, 2023 and 2019, from the District rows (they also count pupils in no School row, q18).
WITH r AS (
  SELECT 'math' AS subject, geographic_division AS d, year, number_tested AS n, try_cast(num_level_3_and_4 AS INTEGER) AS p
  FROM read_parquet('{data}/math_2013_2023.parquet')
  WHERE report_category = 'District' AND grade = 'All Grades' AND student_category = 'All Students' AND year IN (2019, 2023)
  UNION ALL
  SELECT 'ela', geographic_subdivision, year, number_tested, try_cast(level_3_4 AS INTEGER)
  FROM read_parquet('{data}/ela_2013_2023.parquet')
  WHERE report_category = 'District' AND grade = 'All Grades' AND category = 'All Students' AND year IN (2019, 2023)
)
SELECT CASE WHEN grouping(d) = 1 THEN 'CITY' ELSE lpad(d, 2, '0') END AS district,
       sum(n) FILTER (WHERE subject = 'math' AND year = 2023) AS math_tested_2023,
       round(100.0 * sum(p) FILTER (WHERE subject = 'math' AND year = 2023) / sum(n) FILTER (WHERE subject = 'math' AND year = 2023), 1) AS math_2023,
       round(100.0 * sum(p) FILTER (WHERE subject = 'math' AND year = 2019) / sum(n) FILTER (WHERE subject = 'math' AND year = 2019), 1) AS math_2019,
       sum(n) FILTER (WHERE subject = 'ela' AND year = 2023) AS ela_tested_2023,
       round(100.0 * sum(p) FILTER (WHERE subject = 'ela' AND year = 2023) / sum(n) FILTER (WHERE subject = 'ela' AND year = 2023), 1) AS ela_2023,
       round(100.0 * sum(p) FILTER (WHERE subject = 'ela' AND year = 2019) / sum(n) FILTER (WHERE subject = 'ela' AND year = 2019), 1) AS ela_2019
FROM r GROUP BY GROUPING SETS ((d), ()) ORDER BY grouping(d), district
