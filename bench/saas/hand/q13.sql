WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
),
per_org AS (
  SELECT organization_id, bool_or(mrr > 0) AS ever_paid,
         coalesce(sum(mrr) FILTER (WHERE ended_on IS NULL OR ended_on > DATE '2025-12-31'), 0) AS mrr_now
  FROM s WHERE started_on <= DATE '2025-12-31' GROUP BY organization_id
)
SELECT coalesce(o.acquisition_channel, 'unknown') AS channel, count(*) AS orgs,
       count(*) FILTER (WHERE ever_paid) AS ever_paid,
       round(count(*) FILTER (WHERE ever_paid) / count(*), 4) AS ever_paid_share,
       count(*) FILTER (WHERE mrr_now > 0) AS paying_now, coalesce(sum(mrr_now), 0) AS mrr,
       round(sum(mrr_now) / count(*) FILTER (WHERE mrr_now > 0), 2) AS arpa
FROM read_parquet('{data}/organizations.parquet') o LEFT JOIN per_org USING (organization_id)
WHERE o.signed_up_on <= DATE '2025-12-31'
GROUP BY channel ORDER BY channel
