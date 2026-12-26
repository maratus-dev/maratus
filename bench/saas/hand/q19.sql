WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
),
ref AS (
  SELECT 'cancelled' AS grp, subscription_id, organization_id, ended_on AS day0 FROM s
  WHERE mrr > 0 AND ended_on BETWEEN DATE '2025-01-01' AND DATE '2025-12-29' AND ended_on - started_on >= 60
  UNION ALL
  SELECT 'live', subscription_id, organization_id, DATE '2026-01-01' FROM s
  WHERE mrr > 0 AND started_on <= DATE '2025-12-31' AND (ended_on IS NULL OR ended_on > DATE '2025-12-31') AND DATE '2026-01-01' - started_on >= 60
), per_sub AS (
  SELECT grp, subscription_id,
         count(e.event_id) FILTER (WHERE CAST(occurred_at AS DATE) >= day0 - 60 AND CAST(occurred_at AS DATE) < day0 - 30) AS earlier,
         count(e.event_id) FILTER (WHERE CAST(occurred_at AS DATE) >= day0 - 30 AND CAST(occurred_at AS DATE) < day0) AS recent
  FROM ref r LEFT JOIN read_parquet('{data}/usage_events.parquet') e USING (organization_id)
  GROUP BY grp, subscription_id
)
SELECT grp, count(*) AS subscriptions, round(avg(earlier), 3) AS events_days_60_to_31, round(avg(recent), 3) AS events_last_30_days,
       round(sum(recent) / sum(earlier), 4) AS ratio,
       count(*) FILTER (WHERE earlier > 0) AS with_earlier_usage,
       round(count(*) FILTER (WHERE earlier > 0 AND recent <= earlier / 2) / count(*) FILTER (WHERE earlier > 0), 4) AS share_halved,
       round(count(*) FILTER (WHERE recent = 0) / count(*), 4) AS share_silent_last_30
FROM per_sub GROUP BY grp ORDER BY grp
