WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
), charges AS (
  SELECT subscription_id, period_start, max(amount) AS amount,
         CASE WHEN bool_or(status = 'paid') THEN 'paid' WHEN bool_or(status = 'refunded') THEN 'refunded'
              WHEN bool_or(status = 'open') THEN 'open' ELSE 'failed' END AS outcome,
         bool_or(status = 'failed') AS had_failure, count(*) FILTER (WHERE status = 'paid') AS paid_rows,
         min(paid_on) AS first_paid_on
  FROM read_parquet('{data}/invoices.parquet') GROUP BY subscription_id, period_start
)
SELECT c.outcome, CASE WHEN s.ended_on IS NULL OR s.ended_on > DATE '2025-12-31' THEN 'live' ELSE 'ended' END AS subscription,
       count(*) AS charges, count(DISTINCT s.organization_id) AS orgs, sum(c.amount) AS amount
FROM charges c JOIN s USING (subscription_id)
WHERE c.outcome IN ('failed', 'open') AND c.amount > 0 AND c.period_start BETWEEN DATE '2025-12-02' AND DATE '2025-12-31'
GROUP BY 1, 2 ORDER BY 1, 2
