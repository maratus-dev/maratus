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
),
base AS (
  SELECT a.organization_id, a.tier, a.mrr AS start_mrr, coalesce(b.mrr, 0) AS end_mrr
  FROM snap a LEFT JOIN snap b ON b.organization_id = a.organization_id AND b.month_end = DATE '2025-12-31'
  WHERE a.month_end = DATE '2024-12-31'
)
SELECT coalesce(tier, 'all') AS tier_a_year_ago, count(*) AS orgs, count(*) FILTER (WHERE end_mrr > 0) AS still_paying,
       sum(start_mrr) AS start_mrr, sum(end_mrr) AS end_mrr,
       round(sum(end_mrr) / sum(start_mrr), 4) AS nrr, round(sum(least(end_mrr, start_mrr)) / sum(start_mrr), 4) AS grr
FROM base GROUP BY GROUPING SETS ((tier), ()) ORDER BY (tier IS NULL), 1
