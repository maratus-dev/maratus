-- Why people left: separations by category, fiscal 2026 beside fiscal 2025 (October to September).
WITH s AS (
  SELECT separation_category_code AS code, max(separation_category) AS category,
         count(*) FILTER (WHERE personnel_action_effective_date_yyyymm BETWEEN '202410' AND '202509') AS fy2025,
         count(*) FILTER (WHERE personnel_action_effective_date_yyyymm BETWEEN '202510' AND '202609') AS fy2026,
         count(*) FILTER (WHERE personnel_action_effective_date_yyyymm BETWEEN '202510' AND '202609' AND drp_indicator = 'Y') AS fy2026_drp
  FROM read_parquet('{data}/separations.parquet')
  WHERE personnel_action_effective_date_yyyymm BETWEEN '202410' AND '202609'
  GROUP BY 1
)
SELECT code, category, fy2025, round(100.0 * fy2025 / sum(fy2025) OVER (), 1) AS fy2025_pct,
       fy2026, round(100.0 * fy2026 / sum(fy2026) OVER (), 1) AS fy2026_pct, fy2026_drp
FROM s
ORDER BY code;
