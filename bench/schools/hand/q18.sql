-- Students with disabilities, math 2023, in each community district's schools (the School rows): suppression bounds,
-- and beside them the publisher's District row, which also counts pupils that no School row holds.
WITH r AS (
  SELECT report_category AS c, geographic_division AS g, number_tested AS n, try_cast(num_level_3_and_4 AS INTEGER) AS p
  FROM read_parquet('{data}/math_2013_2023.parquet')
  WHERE report_category IN ('School', 'District') AND year = 2023 AND grade = 'All Grades' AND student_category = 'SWD'
),
s AS (
  SELECT substr(g, 1, 2) AS d, count(*) AS schools, count(*) FILTER (WHERE p IS NULL) AS suppressed_schools, sum(n) AS n_all,
         coalesce(sum(n) FILTER (WHERE p IS NULL), 0) AS n_hidden, sum(n) FILTER (WHERE p IS NOT NULL) AS n_shown, sum(p) AS p_shown
  FROM r WHERE c = 'School' GROUP BY 1
)
SELECT s.d AS district, s.schools, s.suppressed_schools, s.n_all AS tested_in_schools, s.n_hidden AS hidden_tested,
       round(100.0 * s.p_shown / s.n_shown, 2) AS published_schools_pct,
       round(100.0 * s.p_shown / s.n_all, 2) AS bound_low_pct,
       round(100.0 * (s.p_shown + s.n_hidden) / s.n_all, 2) AS bound_high_pct,
       w.n AS district_row_tested, round(100.0 * w.p / w.n, 2) AS district_row_pct
FROM s JOIN r w ON w.c = 'District' AND lpad(w.g, 2, '0') = s.d ORDER BY district
