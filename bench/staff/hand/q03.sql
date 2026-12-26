-- Hires and leavers by month of effective date, the last 12 months that have a quarter-end headcount.
WITH a AS (
  SELECT personnel_action_effective_date_yyyymm AS month,
         count(*) FILTER (WHERE accession_category_code IN ('AC', 'AD', 'AE')) AS new_hires,
         count(*) FILTER (WHERE accession_category_code IN ('AA', 'AB')) AS transfers_in
  FROM read_parquet('{data}/accessions.parquet')
  WHERE personnel_action_effective_date_yyyymm BETWEEN '202510' AND '202609'
  GROUP BY 1
), s AS (
  SELECT personnel_action_effective_date_yyyymm AS month,
         count(*) FILTER (WHERE separation_category_code NOT IN ('SA', 'SB')) AS left_government,
         count(*) FILTER (WHERE separation_category_code IN ('SA', 'SB')) AS transfers_out
  FROM read_parquet('{data}/separations.parquet')
  WHERE personnel_action_effective_date_yyyymm BETWEEN '202510' AND '202609'
  GROUP BY 1
)
SELECT month, new_hires, left_government, new_hires - left_government AS net_from_outside, transfers_in, transfers_out
FROM a JOIN s USING (month)
ORDER BY month;
