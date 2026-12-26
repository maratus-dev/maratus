WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
), o AS (SELECT organization_id, coalesce(acquisition_channel, 'unknown') AS channel, signed_up_on FROM read_parquet('{data}/organizations.parquet')),
new_orgs AS (
  SELECT channel, count(*) FILTER (WHERE signed_up_on >= DATE '2025-12-25') AS orgs_last_7_days,
         count(*) AS orgs_december,
         count(*) FILTER (WHERE EXISTS (SELECT 1 FROM s WHERE s.organization_id = o.organization_id AND s.mrr > 0 AND s.started_on <= DATE '2025-12-31')) AS december_orgs_ever_paid
  FROM o WHERE signed_up_on BETWEEN DATE '2025-12-01' AND DATE '2025-12-31' GROUP BY channel
), new_users AS (
  SELECT channel, count(*) FILTER (WHERE joined_on >= DATE '2025-12-25') AS users_last_7_days, count(*) AS users_december
  FROM read_parquet('{data}/users.parquet') u JOIN o USING (organization_id)
  WHERE joined_on BETWEEN DATE '2025-12-01' AND DATE '2025-12-31' GROUP BY channel
)
SELECT channel, coalesce(orgs_last_7_days, 0) AS orgs_last_7_days, coalesce(orgs_december, 0) AS orgs_december,
       coalesce(december_orgs_ever_paid, 0) AS december_orgs_ever_paid,
       coalesce(users_last_7_days, 0) AS users_last_7_days, coalesce(users_december, 0) AS users_december
FROM new_orgs FULL JOIN new_users USING (channel) ORDER BY channel
