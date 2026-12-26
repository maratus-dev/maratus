WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
), members AS (
  SELECT organization_id, count(*) AS active_users FROM read_parquet('{data}/users.parquet')
  WHERE joined_on <= DATE '2025-12-31' AND (deactivated_on IS NULL OR deactivated_on >= DATE '2025-12-31')
  GROUP BY organization_id
)
SELECT organization_id, tier, seats, active_users, active_users - seats AS over_by, mrr,
       count(*) OVER () AS orgs_over_limit, sum(active_users - seats) OVER () AS extra_users_total
FROM s JOIN members USING (organization_id)
WHERE started_on <= DATE '2025-12-31' AND (ended_on IS NULL OR ended_on > DATE '2025-12-31') AND mrr > 0 AND active_users > seats
ORDER BY over_by DESC, organization_id LIMIT 20
