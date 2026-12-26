-- Government-wide quit rate, fiscal 2025 and 2026, with and without the deferred resignation programme.
WITH hc AS (
  SELECT fy, count(*) / 5.0 AS avg_headcount
  FROM read_parquet('{data}/employment.parquet') e
  JOIN (VALUES (2025, '202409'), (2025, '202412'), (2025, '202503'), (2025, '202506'), (2025, '202509'),
               (2026, '202509'), (2026, '202512'), (2026, '202603'), (2026, '202606'), (2026, '202609')) m(fy, snap)
    ON e.snapshot_yyyymm = m.snap
  GROUP BY 1
), s AS (
  SELECT CASE WHEN personnel_action_effective_date_yyyymm <= '202509' THEN 2025 ELSE 2026 END AS fy,
         count(*) AS quits, count(*) FILTER (WHERE drp_indicator = 'Y') AS drp_quits
  FROM read_parquet('{data}/separations.parquet')
  WHERE separation_category_code = 'SC' AND personnel_action_effective_date_yyyymm BETWEEN '202410' AND '202609'
  GROUP BY 1
)
SELECT fy, round(avg_headcount, 1) AS avg_headcount, quits, drp_quits,
       round(100.0 * quits / avg_headcount, 2) AS quit_rate_pct,
       round(100.0 * (quits - drp_quits) / avg_headcount, 2) AS quit_rate_without_drp_pct
FROM hc JOIN s USING (fy)
ORDER BY fy;
