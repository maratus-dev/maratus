-- Trailing twelve months separation rate (leavers of government) at each quarter end, beside one quarter times four.
WITH h AS (
  SELECT snapshot_yyyymm AS quarter_end, count(*) AS headcount
  FROM read_parquet('{data}/employment.parquet') GROUP BY 1
), s AS (
  SELECT left(m, 4) || lpad(CAST(((CAST(right(m, 2) AS INTEGER) + 2) // 3) * 3 AS VARCHAR), 2, '0') AS quarter_end, count(*) AS leavers
  FROM (SELECT personnel_action_effective_date_yyyymm AS m FROM read_parquet('{data}/separations.parquet')
        WHERE separation_category_code NOT IN ('SA', 'SB'))
  WHERE m BETWEEN '202401' AND '202609'
  GROUP BY 1
), w AS (
  SELECT quarter_end, headcount, leavers,
         sum(leavers) OVER (ORDER BY quarter_end ROWS 3 PRECEDING) AS leavers_12m,
         count(leavers) OVER (ORDER BY quarter_end ROWS 3 PRECEDING) AS quarters_of_flows,
         avg(headcount) OVER (ORDER BY quarter_end ROWS 4 PRECEDING) AS avg_headcount_5,
         avg(headcount) OVER (ORDER BY quarter_end ROWS 1 PRECEDING) AS avg_headcount_2
  FROM h LEFT JOIN s USING (quarter_end)
)
SELECT quarter_end, leavers, leavers_12m::BIGINT AS leavers_12m, round(avg_headcount_5, 1) AS avg_headcount,
       round(100.0 * leavers_12m / avg_headcount_5, 2) AS rate_12m_pct,
       round(400.0 * leavers / avg_headcount_2, 2) AS quarter_annualised_pct
FROM w
WHERE quarters_of_flows = 4
ORDER BY quarter_end;
