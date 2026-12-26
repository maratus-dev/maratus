WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
), months AS (
  SELECT CAST(m + INTERVAL 1 MONTH - INTERVAL 1 DAY AS DATE) AS month_end
  FROM generate_series(DATE '2023-01-01', DATE '2025-12-01', INTERVAL 1 MONTH) t(m)
), snap AS (
  SELECT month_end, organization_id, sum(mrr) AS mrr, max(tier) AS tier
  FROM months JOIN s ON s.started_on <= month_end AND (s.ended_on IS NULL OR s.ended_on > month_end)
  WHERE mrr > 0 GROUP BY month_end, organization_id
), first_seen AS (
  SELECT organization_id, min(month_end) AS first_end FROM snap GROUP BY organization_id
), grid AS (
  SELECT m.month_end, f.organization_id, f.first_end, CAST(date_trunc('month', m.month_end) - INTERVAL 1 DAY AS DATE) AS prev_end
  FROM months m CROSS JOIN first_seen f WHERE m.month_end >= DATE '2025-01-01'
), pairs AS (
  SELECT g.month_end, g.organization_id, coalesce(prev.mrr, 0) AS before, coalesce(cur.mrr, 0) AS after,
         g.first_end < g.month_end AS paid_before
  FROM grid g
  LEFT JOIN snap cur ON cur.organization_id = g.organization_id AND cur.month_end = g.month_end
  LEFT JOIN snap prev ON prev.organization_id = g.organization_id AND prev.month_end = g.prev_end
  WHERE prev.mrr IS NOT NULL OR cur.mrr IS NOT NULL
)
SELECT strftime(month_end, '%Y-%m') AS month, sum(before) AS start_mrr,
       sum(CASE WHEN before = 0 AND NOT paid_before THEN after ELSE 0 END) AS new_mrr,
       sum(CASE WHEN before = 0 AND paid_before THEN after ELSE 0 END) AS reactivation_mrr,
       sum(CASE WHEN before > 0 AND after > before THEN after - before ELSE 0 END) AS expansion_mrr,
       sum(CASE WHEN after > 0 AND after < before THEN before - after ELSE 0 END) AS contraction_mrr,
       sum(CASE WHEN after = 0 THEN before ELSE 0 END) AS churned_mrr,
       sum(after) AS end_mrr
FROM pairs GROUP BY month_end ORDER BY month_end
