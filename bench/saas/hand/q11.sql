WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
),
seen AS (
  SELECT organization_id, count(user_id) AS human_events, count(*) AS events FROM read_parquet('{data}/usage_events.parquet')
  WHERE occurred_at >= TIMESTAMP '2025-12-02' AND occurred_at < TIMESTAMP '2026-01-01' GROUP BY organization_id
)
SELECT coalesce(tier, 'all') AS tier, count(*) AS paying_orgs,
       count(*) FILTER (WHERE events IS NULL) AS silent_orgs,
       round(count(*) FILTER (WHERE events IS NULL) / count(*), 4) AS silent_share,
       sum(mrr) AS mrr, coalesce(sum(mrr) FILTER (WHERE events IS NULL), 0) AS silent_mrr,
       count(*) FILTER (WHERE coalesce(human_events, 0) = 0) AS orgs_without_a_person
FROM s LEFT JOIN seen USING (organization_id) WHERE started_on <= DATE '2025-12-31' AND (ended_on IS NULL OR ended_on > DATE '2025-12-31') AND mrr > 0
GROUP BY GROUPING SETS ((tier), ()) ORDER BY (tier IS NULL), 1
