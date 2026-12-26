WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
),
o AS (SELECT organization_id, signed_up_on FROM read_parquet('{data}/organizations.parquet') WHERE signed_up_on BETWEEN DATE '2025-01-01' AND DATE '2025-09-30'),
first_two_weeks AS (
  SELECT organization_id, count(DISTINCT user_id) AS users, count(*) FILTER (WHERE event_type = 'report_run') AS reports
  FROM read_parquet('{data}/usage_events.parquet') e JOIN o USING (organization_id)
  WHERE CAST(occurred_at AS DATE) BETWEEN signed_up_on AND signed_up_on + 13
  GROUP BY organization_id
)
SELECT CASE WHEN users >= 2 AND reports >= 1 THEN 'activated' ELSE 'not activated' END AS grp, count(*) AS orgs,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM s WHERE s.organization_id = o.organization_id AND s.mrr > 0
                        AND s.started_on <= o.signed_up_on + 90 AND (s.ended_on IS NULL OR s.ended_on > o.signed_up_on + 90))) AS paying_on_day_90,
       round(paying_on_day_90 / count(*), 4) AS paying_share
FROM o LEFT JOIN first_two_weeks USING (organization_id)
GROUP BY grp ORDER BY grp
