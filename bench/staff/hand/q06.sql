-- Attrition of fiscal 2025 by department: separations over the mean of five quarter-end headcounts.
WITH q AS (
  SELECT department_code, max(department) AS department, count(*) / 5.0 AS avg_headcount
  FROM read_parquet('{data}/employment.parquet')
  WHERE snapshot_yyyymm IN ('202409', '202412', '202503', '202506', '202509')
  GROUP BY 1
), s AS (
  SELECT department_code, count(*) AS separations,
         count(*) FILTER (WHERE separation_category_code IN ('SA', 'SB')) AS transfers_out
  FROM read_parquet('{data}/separations.parquet')
  WHERE personnel_action_effective_date_yyyymm BETWEEN '202410' AND '202509'
  GROUP BY 1
)
SELECT department_code, department, round(avg_headcount, 1) AS avg_headcount, coalesce(separations, 0) AS separations,
       coalesce(transfers_out, 0) AS of_which_transfers_out,
       round(100.0 * coalesce(separations, 0) / avg_headcount, 1) AS attrition_pct,
       round(100.0 * (coalesce(separations, 0) - coalesce(transfers_out, 0)) / avg_headcount, 1) AS attrition_without_transfers_pct
FROM q LEFT JOIN s USING (department_code)
WHERE avg_headcount >= 1000
ORDER BY attrition_pct DESC, department_code;
