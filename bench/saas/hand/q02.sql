SELECT CAST(occurred_at AS DATE) AS day, count(DISTINCT user_id) AS active_users,
       count(DISTINCT organization_id) AS active_orgs, count(*) AS events,
       count(*) FILTER (WHERE user_id IS NULL) AS events_without_user
FROM read_parquet('{data}/usage_events.parquet') WHERE occurred_at >= TIMESTAMP '2025-12-18' AND occurred_at < TIMESTAMP '2026-01-01'
GROUP BY day ORDER BY day
