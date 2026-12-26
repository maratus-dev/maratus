WITH s AS (
  SELECT s.*, p.tier, p.billing_interval, p.monthly_price + p.seat_price * s.seats AS mrr
  FROM read_parquet('{data}/subscriptions.parquet') s JOIN read_parquet('{data}/plans.parquet') p USING (plan_id)
), charges AS (
  SELECT subscription_id, period_start, max(amount) AS amount,
         CASE WHEN bool_or(status = 'paid') THEN 'paid' WHEN bool_or(status = 'refunded') THEN 'refunded'
              WHEN bool_or(status = 'open') THEN 'open' ELSE 'failed' END AS outcome,
         bool_or(status = 'failed') AS had_failure, count(*) FILTER (WHERE status = 'paid') AS paid_rows,
         min(paid_on) AS first_paid_on
  FROM read_parquet('{data}/invoices.parquet') GROUP BY subscription_id, period_start
),
failed AS (
  SELECT tier, count(*) AS failed_charges, count(*) FILTER (WHERE outcome IN ('paid', 'refunded')) AS recovered,
         median(first_paid_on - period_start) FILTER (WHERE outcome = 'paid') AS median_days_to_pay,
         coalesce(sum(amount) FILTER (WHERE outcome IN ('failed', 'open')), 0) AS unrecovered_amount
  FROM charges JOIN s USING (subscription_id)
  WHERE had_failure AND amount > 0 AND period_start BETWEEN DATE '2025-01-01' AND DATE '2025-12-31'
  GROUP BY GROUPING SETS ((tier), ())
), lost AS (
  SELECT tier, count(*) AS non_payment_cancellations,
         count(*) FILTER (WHERE EXISTS (SELECT 1 FROM charges c WHERE c.subscription_id = s.subscription_id
                          AND c.outcome IN ('failed', 'open') AND c.period_start >= s.ended_on - 60)) AS with_unpaid_charge
  FROM s WHERE cancel_reason = 'non_payment' AND mrr > 0 AND started_on <= ended_on
           AND ended_on BETWEEN DATE '2025-01-01' AND DATE '2025-12-31'
  GROUP BY GROUPING SETS ((tier), ())
)
SELECT coalesce(failed.tier, 'all') AS tier, failed_charges, recovered, round(recovered / failed_charges, 4) AS recovery_rate,
       median_days_to_pay, unrecovered_amount, non_payment_cancellations, with_unpaid_charge
FROM failed LEFT JOIN lost ON lost.tier IS NOT DISTINCT FROM failed.tier
ORDER BY (failed.tier IS NULL), 1
