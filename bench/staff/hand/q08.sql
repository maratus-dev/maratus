-- Do hires and leavers explain the change of headcount? Quarter by quarter.
WITH h AS (
  SELECT snapshot_yyyymm AS quarter_end, count(*) AS headcount
  FROM read_parquet('{data}/employment.parquet') GROUP BY 1
), f AS (
  SELECT personnel_action_effective_date_yyyymm AS m, 1 AS sign FROM read_parquet('{data}/accessions.parquet')
  UNION ALL
  SELECT personnel_action_effective_date_yyyymm, -1 FROM read_parquet('{data}/separations.parquet')
), q AS (
  SELECT left(m, 4) || lpad(CAST(((CAST(right(m, 2) AS INTEGER) + 2) // 3) * 3 AS VARCHAR), 2, '0') AS quarter_end,
         count(*) FILTER (WHERE sign = 1) AS accessions, count(*) FILTER (WHERE sign = -1) AS separations
  FROM f WHERE m BETWEEN '202401' AND '202609'
  GROUP BY 1
), j AS (
  SELECT quarter_end, lag(headcount) OVER (ORDER BY quarter_end) AS headcount_start, headcount AS headcount_end FROM h
)
SELECT quarter_end, headcount_start, accessions, separations, headcount_end,
       headcount_end - headcount_start AS actual_change,
       accessions - separations AS change_from_flows,
       (headcount_end - headcount_start) - (accessions - separations) AS unexplained
FROM j JOIN q USING (quarter_end)
ORDER BY quarter_end;
