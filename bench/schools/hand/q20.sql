-- Math 2019 -> 2022 on the same district-run schools, by quartile of 2018-19 Economic Need Index.
-- Schools of equal need are in one quartile (ntile, used until 23 Dec 2026, split those at 61.3, 80.2 and 90.6 by their code).
WITH r AS (
  SELECT geographic_division AS dbn, year, number_tested AS n, try_cast(num_level_3_and_4 AS INTEGER) AS p
  FROM read_parquet('{data}/math_2013_2023.parquet')
  WHERE report_category = 'School' AND student_category = 'All Students' AND grade = 'All Grades' AND year IN (2019, 2022)
),
e AS (
  SELECT dbn, CASE WHEN economic_need_index LIKE 'Above%' THEN 95.0 ELSE try_cast(replace(economic_need_index, '%', '') AS DOUBLE) END AS eni
  FROM read_parquet('{data}/demographics_2017_2022.parquet') WHERE year = '2018-19'
),
m AS (
  SELECT a.dbn, a.n AS n19, a.p AS p19, b.n AS n22, b.p AS p22, greatest(CAST(ceil(4 * percent_rank() OVER (ORDER BY e.eni)) AS INTEGER), 1) AS q, e.eni
  FROM r a JOIN r b ON a.dbn = b.dbn AND b.year = 2022 JOIN e ON e.dbn = a.dbn
  WHERE a.year = 2019 AND a.p IS NOT NULL AND b.p IS NOT NULL
)
SELECT CASE WHEN grouping(q) = 1 THEN 'all' ELSE q::VARCHAR END AS eni_quartile, count(*) AS schools,
       min(eni) AS eni_from, max(eni) AS eni_to, sum(n19) AS tested_2019, sum(n22) AS tested_2022,
       round(100.0 * sum(p19) / sum(n19), 2) AS pct_2019, round(100.0 * sum(p22) / sum(n22), 2) AS pct_2022,
       round(100.0 * sum(p22) / sum(n22) - 100.0 * sum(p19) / sum(n19), 2) AS change_points
FROM m GROUP BY GROUPING SETS ((q), ()) ORDER BY grouping(q), eni_quartile
