-- Headcount against the same quarter end a year before (2025-09 and 2026-09) by department.
WITH h AS (
  SELECT department_code, max(department) AS department,
         count(*) FILTER (WHERE snapshot_yyyymm = '202509') AS headcount_2025_09,
         count(*) FILTER (WHERE snapshot_yyyymm = '202609') AS headcount_2026_09
  FROM read_parquet('{data}/employment.parquet')
  WHERE snapshot_yyyymm IN ('202509', '202609')
  GROUP BY ROLLUP (department_code)
)
SELECT coalesce(department_code, 'TOTAL') AS department_code,
       CASE WHEN department_code IS NULL THEN 'ALL DEPARTMENTS' ELSE department END AS department,
       headcount_2025_09, headcount_2026_09,
       headcount_2026_09 - headcount_2025_09 AS change,
       round(100.0 * (headcount_2026_09 - headcount_2025_09) / nullif(headcount_2025_09, 0), 1) AS change_pct
FROM h
ORDER BY (department_code IS NULL) DESC, change, 1;
