-- Do new people stay? Leaving rate of staff with under one year of service against everyone else.
-- Service is counted from the service computation date to the end of the snapshot month or of the month of leaving.
WITH m(fy, snap) AS (
  VALUES (2025, '202409'), (2025, '202412'), (2025, '202503'), (2025, '202506'), (2025, '202509'),
         (2026, '202509'), (2026, '202512'), (2026, '202603'), (2026, '202606'), (2026, '202609')
), e AS (
  SELECT snapshot_yyyymm AS snap,
         date_diff('day', try_cast(service_computation_date_leave AS DATE), last_day(strptime(snapshot_yyyymm, '%Y%m')::DATE)) AS days
  FROM read_parquet('{data}/employment.parquet')
  WHERE snapshot_yyyymm >= '202409'
), h AS (
  SELECT fy, CASE WHEN days < 365.25 THEN 'under 1 year' ELSE '1 year or more' END AS service, count(*) / 5.0 AS avg_headcount
  FROM e JOIN m USING (snap)
  WHERE days IS NOT NULL
  GROUP BY 1, 2
), l AS (
  SELECT personnel_action_effective_date_yyyymm AS month,
         date_diff('day', try_cast(service_computation_date_leave AS DATE), last_day(strptime(personnel_action_effective_date_yyyymm, '%Y%m')::DATE)) AS days
  FROM read_parquet('{data}/separations.parquet')
  WHERE personnel_action_effective_date_yyyymm BETWEEN '202410' AND '202609' AND separation_category_code NOT IN ('SA', 'SB')
), s AS (
  SELECT CASE WHEN month <= '202509' THEN 2025 ELSE 2026 END AS fy,
         CASE WHEN days < 365.25 THEN 'under 1 year' ELSE '1 year or more' END AS service, count(*) AS leavers
  FROM l WHERE days IS NOT NULL
  GROUP BY 1, 2
)
SELECT fy, service, round(avg_headcount, 1) AS avg_headcount, leavers, round(100.0 * leavers / avg_headcount, 1) AS leaving_rate_pct
FROM h JOIN s USING (fy, service)
ORDER BY fy, service DESC;
