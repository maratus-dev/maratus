WITH charges AS (
  SELECT subscription_id, period_start, max(amount) AS amount,
         CASE WHEN bool_or(status = 'paid') THEN 'paid' WHEN bool_or(status = 'refunded') THEN 'refunded'
              WHEN bool_or(status = 'open') THEN 'open' ELSE 'failed' END AS outcome,
         bool_or(status = 'failed') AS had_failure, count(*) FILTER (WHERE status = 'paid') AS paid_rows,
         min(paid_on) AS first_paid_on
  FROM read_parquet('{data}/invoices.parquet') GROUP BY subscription_id, period_start
)
SELECT strftime(period_start, '%Y-%m') AS month, count(*) AS charges, sum(amount) AS billed,
       coalesce(sum(amount) FILTER (WHERE outcome = 'paid'), 0) AS collected,
       coalesce(sum(amount) FILTER (WHERE outcome = 'refunded'), 0) AS refunded,
       coalesce(sum(amount) FILTER (WHERE outcome = 'open'), 0) AS still_open,
       coalesce(sum(amount) FILTER (WHERE outcome = 'failed'), 0) AS failed,
       round(sum(amount) FILTER (WHERE outcome = 'paid') / sum(amount), 4) AS collection_rate,
       count(*) FILTER (WHERE paid_rows > 1) AS charges_paid_twice_or_more,
       coalesce(sum(amount * (paid_rows - 1)) FILTER (WHERE paid_rows > 1), 0) AS excess_paid
FROM charges WHERE amount > 0 AND period_start BETWEEN DATE '2025-01-01' AND DATE '2025-12-31'
GROUP BY month ORDER BY month
