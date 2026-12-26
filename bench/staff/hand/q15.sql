-- New hires (transfers not counted) of fiscal 2026 against fiscal 2025 by department.
WITH g AS (
  SELECT department_code, max(department) AS department,
         count(*) FILTER (WHERE personnel_action_effective_date_yyyymm <= '202509') AS fy2025,
         count(*) FILTER (WHERE personnel_action_effective_date_yyyymm >= '202510') AS fy2026
  FROM read_parquet('{data}/accessions.parquet')
  WHERE personnel_action_effective_date_yyyymm BETWEEN '202410' AND '202609' AND accession_category_code IN ('AC', 'AD', 'AE')
  GROUP BY ROLLUP (department_code)
)
SELECT coalesce(department_code, 'TOTAL') AS department_code,
       CASE WHEN department_code IS NULL THEN 'ALL DEPARTMENTS' ELSE department END AS department,
       fy2025, fy2026, fy2026 - fy2025 AS change, round(100.0 * (fy2026 - fy2025) / nullif(fy2025, 0), 1) AS change_pct
FROM g
WHERE fy2025 + fy2026 >= 1000
ORDER BY (department_code IS NULL) DESC, fy2025 + fy2026 DESC, 1;
