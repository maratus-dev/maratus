WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
)
SELECT coalesce(tier, 'all') AS tier, coalesce(billing_interval, 'all') AS billing_interval,
       count(DISTINCT organization_id) AS paying_orgs, sum(mrr) AS mrr, 12 * sum(mrr) AS arr
FROM s WHERE started_on <= DATE '2025-12-31' AND (ended_on IS NULL OR ended_on > DATE '2025-12-31') AND mrr > 0
GROUP BY GROUPING SETS ((tier, billing_interval), ())
ORDER BY (tier IS NULL), 1, 2
