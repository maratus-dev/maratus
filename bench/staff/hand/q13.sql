-- Employees per supervisor (supervisory status 2 and 4), 2025-09 and 2026-09, by large department.
WITH g AS (
  SELECT department_code, max(department) AS department,
         count(*) FILTER (WHERE snapshot_yyyymm = '202509' AND supervisory_status_code IN ('2', '4')) AS sup_2025,
         count(*) FILTER (WHERE snapshot_yyyymm = '202509' AND supervisory_status_code IN ('5', '6', '7', '8')) AS other_2025,
         count(*) FILTER (WHERE snapshot_yyyymm = '202609' AND supervisory_status_code IN ('2', '4')) AS sup_2026,
         count(*) FILTER (WHERE snapshot_yyyymm = '202609' AND supervisory_status_code IN ('5', '6', '7', '8')) AS other_2026
  FROM read_parquet('{data}/employment.parquet')
  WHERE snapshot_yyyymm IN ('202509', '202609')
  GROUP BY ROLLUP (department_code)
)
SELECT coalesce(department_code, 'TOTAL') AS department_code,
       CASE WHEN department_code IS NULL THEN 'ALL DEPARTMENTS' ELSE department END AS department,
       sup_2025, round(1.0 * other_2025 / nullif(sup_2025, 0), 2) AS per_supervisor_2025,
       sup_2026, round(1.0 * other_2026 / nullif(sup_2026, 0), 2) AS per_supervisor_2026
FROM g
WHERE sup_2026 + other_2026 >= 5000
ORDER BY (department_code IS NULL) DESC, sup_2026 + other_2026 DESC, 1;
