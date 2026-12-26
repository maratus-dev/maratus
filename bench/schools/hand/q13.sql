-- Citywide math proficiency by ethnicity and the gaps (percentage points), grades 3-8.
WITH r AS (
  SELECT year, student_category AS g, 100.0 * try_cast(num_level_3_and_4 AS INTEGER) / number_tested AS pct
  FROM read_parquet('{data}/math_2013_2023.parquet')
  WHERE report_category = 'Citywide' AND grade = 'All Grades' AND student_category IN ('Asian', 'Black', 'Hispanic', 'White')
)
SELECT year,
       round(max(pct) FILTER (WHERE g = 'Asian'), 1) AS asian, round(max(pct) FILTER (WHERE g = 'White'), 1) AS white,
       round(max(pct) FILTER (WHERE g = 'Black'), 1) AS black, round(max(pct) FILTER (WHERE g = 'Hispanic'), 1) AS hispanic,
       round(max(pct) FILTER (WHERE g = 'White') - max(pct) FILTER (WHERE g = 'Black'), 1) AS white_black_gap,
       round(max(pct) FILTER (WHERE g = 'White') - max(pct) FILTER (WHERE g = 'Hispanic'), 1) AS white_hispanic_gap
FROM r GROUP BY year ORDER BY year
