WITH e AS (
  SELECT CAST(occurred_at AS DATE) AS day, user_id, organization_id FROM read_parquet('{data}/usage_events.parquet')
  WHERE occurred_at >= TIMESTAMP '2025-01-01' AND occurred_at < TIMESTAMP '2026-01-01'
), daily AS (SELECT day, count(DISTINCT user_id) AS dau FROM e GROUP BY day),
monthly AS (
  SELECT date_trunc('month', day) AS month, count(DISTINCT user_id) AS mau, count(DISTINCT organization_id) AS active_orgs
  FROM e GROUP BY 1
), avg_dau AS (SELECT date_trunc('month', day) AS month, sum(dau) / day(last_day(min(day))) AS dau FROM daily GROUP BY 1)
SELECT strftime(month, '%Y-%m') AS month, mau, round(dau, 1) AS avg_dau, round(dau / mau, 4) AS stickiness, active_orgs
FROM monthly JOIN avg_dau USING (month) ORDER BY month
