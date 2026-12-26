WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
), months AS (
  SELECT CAST(m + INTERVAL 1 MONTH - INTERVAL 1 DAY AS DATE) AS month_end
  FROM generate_series(DATE '2023-01-01', DATE '2025-12-01', INTERVAL 1 MONTH) t(m)
), snap AS (
  SELECT month_end, organization_id, sum(mrr) AS mrr, max(tier) AS tier
  FROM months JOIN s ON s.started_on <= month_end AND (s.ended_on IS NULL OR s.ended_on > month_end)
  WHERE mrr > 0 GROUP BY month_end, organization_id
),
first_paid AS (SELECT organization_id, min(month_end) AS first_end FROM snap GROUP BY organization_id),
cohort AS (
  SELECT f.organization_id, f.first_end, snap.mrr AS mrr0
  FROM first_paid f JOIN snap ON snap.organization_id = f.organization_id AND snap.month_end = f.first_end
), aged AS (
  SELECT c.organization_id, year(first_end) || '-Q' || quarter(first_end) AS cohort, k, mrr0,
         last_day(first_end + to_months(CAST(k AS INTEGER))) AS at_end
  FROM cohort c CROSS JOIN (VALUES (3), (6), (12)) t(k)
), whole AS (  -- a cell is shown only when every month of the cohort quarter is old enough
  SELECT cohort, k FROM aged
  GROUP BY cohort, k
  HAVING last_day(make_date(CAST(left(cohort, 4) AS INTEGER), 3 * CAST(right(cohort, 1) AS INTEGER), 1) + to_months(CAST(k AS INTEGER))) <= DATE '2025-12-31'
)
SELECT cohort, k AS months_after, count(*) AS orgs, count(snap.mrr) AS orgs_paying, sum(mrr0) AS first_mrr,
       coalesce(sum(snap.mrr), 0) AS later_mrr, round(coalesce(sum(snap.mrr), 0) / sum(mrr0), 4) AS net_revenue_retention,
       round(count(snap.mrr) / count(*), 4) AS logo_retention
FROM aged a JOIN whole USING (cohort, k)
LEFT JOIN snap ON snap.organization_id = a.organization_id AND snap.month_end = a.at_end
GROUP BY cohort, k ORDER BY cohort, k
