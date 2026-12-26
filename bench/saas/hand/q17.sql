WITH born AS (
  SELECT 'user' AS entity, user_id AS id, date_trunc('month', joined_on) AS cohort FROM read_parquet('{data}/users.parquet')
  UNION ALL
  SELECT 'organization', organization_id, date_trunc('month', signed_up_on) FROM read_parquet('{data}/organizations.parquet')
), active AS (
  SELECT DISTINCT 'user' AS entity, user_id AS id, date_trunc('month', occurred_at) AS month FROM read_parquet('{data}/usage_events.parquet') WHERE user_id IS NOT NULL
  UNION ALL
  SELECT DISTINCT 'organization', organization_id, date_trunc('month', occurred_at) FROM read_parquet('{data}/usage_events.parquet')
), cells AS (
  SELECT born.entity, born.cohort, t.k, count(*) AS size, count(active.id) AS still
  FROM born CROSS JOIN (VALUES (1), (2), (3)) t(k)
  LEFT JOIN active ON active.entity = born.entity AND active.id = born.id
                  AND active.month = born.cohort + to_months(CAST(t.k AS INTEGER))
  WHERE born.cohort BETWEEN DATE '2025-01-01' AND DATE '2025-09-01'
  GROUP BY born.entity, born.cohort, t.k
)
SELECT entity, strftime(cohort, '%Y-%m') AS cohort, max(size) AS size,
       round(max(still) FILTER (WHERE k = 1) / max(size), 4) AS month_1,
       round(max(still) FILTER (WHERE k = 2) / max(size), 4) AS month_2,
       round(max(still) FILTER (WHERE k = 3) / max(size), 4) AS month_3
FROM cells GROUP BY entity, cells.cohort ORDER BY entity, cells.cohort
