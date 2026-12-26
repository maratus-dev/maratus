WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
)
SELECT cancel_reason, count(*) AS cancelled_subscriptions, sum(mrr) AS lost_mrr,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM s n WHERE n.organization_id = s.organization_id AND n.mrr > 0
                                      AND n.started_on > s.ended_on AND n.started_on <= DATE '2025-12-31'
                                      AND (n.ended_on IS NULL OR n.ended_on > DATE '2025-12-31'))) AS since_returned
FROM s WHERE ended_on BETWEEN DATE '2025-10-01' AND DATE '2025-12-31' AND started_on <= ended_on AND mrr > 0
GROUP BY cancel_reason ORDER BY lost_mrr DESC, cancel_reason
