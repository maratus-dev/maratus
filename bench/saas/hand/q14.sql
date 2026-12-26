WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
),
paying AS (SELECT organization_id, tier FROM s WHERE started_on <= DATE '2025-12-31' AND (ended_on IS NULL OR ended_on > DATE '2025-12-31') AND mrr > 0),
used AS (
  SELECT DISTINCT organization_id, event_type FROM read_parquet('{data}/usage_events.parquet')
  WHERE occurred_at >= TIMESTAMP '2025-12-04' AND occurred_at < TIMESTAMP '2026-01-01'
), features AS (SELECT DISTINCT event_type FROM read_parquet('{data}/usage_events.parquet'))
SELECT tier, event_type, count(*) AS paying_orgs, count(used.organization_id) AS orgs_using,
       round(count(used.organization_id) / count(*), 4) AS adoption
FROM paying CROSS JOIN features LEFT JOIN used USING (organization_id, event_type)
GROUP BY tier, event_type ORDER BY tier, event_type
