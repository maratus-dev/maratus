-- Fiscal 2025 bridge by department: headcount 2024-09, flows by kind, headcount 2025-09, and what the flows do not explain.
WITH h AS (
  SELECT department_code, max(department) AS department,
         count(*) FILTER (WHERE snapshot_yyyymm = '202409') AS start_hc,
         count(*) FILTER (WHERE snapshot_yyyymm = '202509') AS end_hc
  FROM read_parquet('{data}/employment.parquet')
  WHERE snapshot_yyyymm IN ('202409', '202509')
  GROUP BY 1
), a AS (
  SELECT department_code,
         count(*) FILTER (WHERE accession_category_code IN ('AC', 'AD', 'AE')) AS new_hires,
         count(*) FILTER (WHERE accession_category_code IN ('AA', 'AB')) AS transfers_in
  FROM read_parquet('{data}/accessions.parquet')
  WHERE personnel_action_effective_date_yyyymm BETWEEN '202410' AND '202509'
  GROUP BY 1
), s AS (
  SELECT department_code,
         count(*) FILTER (WHERE separation_category_code = 'SC') AS quits,
         count(*) FILTER (WHERE separation_category_code IN ('SD', 'SE', 'SG')) AS retirements,
         count(*) FILTER (WHERE separation_category_code IN ('SH', 'SJ', 'SL')) AS other_separations,
         count(*) FILTER (WHERE separation_category_code IN ('SA', 'SB')) AS transfers_out
  FROM read_parquet('{data}/separations.parquet')
  WHERE personnel_action_effective_date_yyyymm BETWEEN '202410' AND '202509'
  GROUP BY 1
), d AS (
  -- every department that has a headcount at either end or a flow between them
  SELECT department_code FROM h UNION SELECT department_code FROM a UNION SELECT department_code FROM s
), b AS (
  SELECT department_code, department, coalesce(start_hc, 0) AS start_hc, coalesce(new_hires, 0) AS new_hires, coalesce(transfers_in, 0) AS transfers_in,
         coalesce(quits, 0) AS quits, coalesce(retirements, 0) AS retirements, coalesce(other_separations, 0) AS other_separations,
         coalesce(transfers_out, 0) AS transfers_out, coalesce(end_hc, 0) AS end_hc
  FROM d LEFT JOIN h USING (department_code) LEFT JOIN a USING (department_code) LEFT JOIN s USING (department_code)
), r AS (
  SELECT department_code, max(department) AS department, sum(start_hc)::BIGINT AS start_hc, sum(new_hires)::BIGINT AS new_hires,
         sum(transfers_in)::BIGINT AS transfers_in, sum(quits)::BIGINT AS quits, sum(retirements)::BIGINT AS retirements,
         sum(other_separations)::BIGINT AS other_separations, sum(transfers_out)::BIGINT AS transfers_out, sum(end_hc)::BIGINT AS end_hc
  FROM b GROUP BY ROLLUP (department_code)
)
SELECT coalesce(department_code, 'TOTAL') AS department_code,
       CASE WHEN department_code IS NULL THEN 'ALL DEPARTMENTS' ELSE department END AS department,
       start_hc, new_hires, transfers_in, quits, retirements, other_separations, transfers_out, end_hc,
       end_hc - (start_hc + new_hires + transfers_in - quits - retirements - other_separations - transfers_out) AS unexplained
FROM r
WHERE start_hc >= 5000
ORDER BY (department_code IS NULL) DESC, start_hc DESC, 1;
