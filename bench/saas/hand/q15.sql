WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
), members AS (
  SELECT organization_id, count(*) AS active_users FROM read_parquet('{data}/users.parquet')
  WHERE joined_on <= DATE '2025-12-31' AND (deactivated_on IS NULL OR deactivated_on >= DATE '2025-12-31')
  GROUP BY organization_id
)
SELECT coalesce(tier, 'all') AS tier, count(*) AS paying_orgs, sum(seats) AS seats_bought,
       sum(coalesce(active_users, 0)) AS active_users,
       round(sum(least(coalesce(active_users, 0), seats)) / sum(seats), 4) AS seat_utilisation,
       round(sum(coalesce(active_users, 0)) / sum(seats), 4) AS users_per_seat,
       count(*) FILTER (WHERE active_users IS NULL) AS orgs_with_no_users,
       count(*) FILTER (WHERE active_users > seats) AS orgs_over_limit
FROM s LEFT JOIN members USING (organization_id) WHERE started_on <= DATE '2025-12-31' AND (ended_on IS NULL OR ended_on > DATE '2025-12-31') AND mrr > 0
GROUP BY GROUPING SETS ((tier), ()) ORDER BY (tier IS NULL), 1
