-- Age profile by large department at 2026-09: under 30, 55 and over, 65 and over.
WITH g AS (
  SELECT department_code, max(department) AS department, count(*) AS headcount,
         count(*) FILTER (WHERE age_bracket IN ('LESS THAN 20', '20-24', '25-29', '30-34', '35-39', '40-44', '45-49', '50-54', '55-59', '60-64', '65 OR MORE')) AS with_age,
         count(*) FILTER (WHERE age_bracket IN ('LESS THAN 20', '20-24', '25-29')) AS under_30,
         count(*) FILTER (WHERE age_bracket IN ('55-59', '60-64', '65 OR MORE')) AS age_55_plus,
         count(*) FILTER (WHERE age_bracket = '65 OR MORE') AS age_65_plus
  FROM read_parquet('{data}/employment.parquet')
  WHERE snapshot_yyyymm = '202609'
  GROUP BY ROLLUP (department_code)
)
SELECT coalesce(department_code, 'TOTAL') AS department_code,
       CASE WHEN department_code IS NULL THEN 'ALL DEPARTMENTS' ELSE department END AS department,
       headcount, with_age,
       round(100.0 * under_30 / with_age, 1) AS under_30_pct,
       round(100.0 * age_55_plus / with_age, 1) AS age_55_plus_pct,
       round(100.0 * age_65_plus / with_age, 1) AS age_65_plus_pct
FROM g
WHERE headcount >= 5000
ORDER BY (department_code IS NULL) DESC, age_55_plus_pct DESC, 1;
