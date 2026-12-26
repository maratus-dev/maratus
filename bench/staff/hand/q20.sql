-- Did General Schedule pay rise, or did the grades change? Full-time GS with published pay, 2025-09 to 2026-09.
-- Kitagawa's two terms (1955): rate = the change of a grade's pay at the mean of its two shares; mix = the change of its share at the mean of its two
-- pays, counted from the mean of the whole's two averages (so a grade that pays less than the average and gains people lowers it).
-- The last two columns are the split at the new shares and the old pay, which this question asked for until 23 Dec 2026.
WITH e AS (
  SELECT snapshot_yyyymm AS snap, CAST(grade AS INTEGER) AS grade, CAST(annualized_adjusted_basic_pay AS DOUBLE) AS pay
  FROM read_parquet('{data}/employment.parquet')
  WHERE snapshot_yyyymm IN ('202509', '202609') AND pay_plan_code = 'GS' AND work_schedule_code = 'F'
    AND try_cast(annualized_adjusted_basic_pay AS DOUBLE) > 0 AND try_cast(grade AS INTEGER) IS NOT NULL
), g AS (
  SELECT grade,
         count(*) FILTER (WHERE snap = '202509') AS n0, count(*) FILTER (WHERE snap = '202609') AS n1,
         avg(pay) FILTER (WHERE snap = '202509') AS p0, avg(pay) FILTER (WHERE snap = '202609') AS p1
  FROM e GROUP BY 1
), x AS (
  SELECT grade, n0, n1, p0, p1, n0 / sum(n0) OVER () AS s0, n1 / sum(n1) OVER () AS s1,
         sum(n0 * p0) OVER () / sum(n0) OVER () AS a0, sum(n1 * p1) OVER () / sum(n1) OVER () AS a1
  FROM g
), y AS (
  SELECT *, (p1 - p0) * (s0 + s1) / 2 AS rate, (s1 - s0) * ((p0 + p1) / 2 - (a0 + a1) / 2) AS mix, s1 * (p1 - p0) AS rate_new, (s1 - s0) * p0 AS mix_old
  FROM x
)
SELECT grade, n_2025_09, n_2026_09, avg_pay_2025_09, avg_pay_2026_09, change, rate_effect, mix_effect, rate_at_new_shares, mix_at_old_pay
FROM (
  SELECT 0 AS o, 'ALL' AS grade, sum(n0)::BIGINT AS n_2025_09, sum(n1)::BIGINT AS n_2026_09,
         round(any_value(a0), 2) AS avg_pay_2025_09, round(any_value(a1), 2) AS avg_pay_2026_09, round(any_value(a1) - any_value(a0), 2) AS change,
         round(sum(rate), 2) AS rate_effect, round(sum(mix), 2) AS mix_effect, round(sum(rate_new), 2) AS rate_at_new_shares, round(sum(mix_old), 2) AS mix_at_old_pay
  FROM y
  UNION ALL
  SELECT grade, lpad(CAST(grade AS VARCHAR), 2, '0'), n0, n1, round(p0, 2), round(p1, 2), round(p1 - p0, 2), round(rate, 2), round(mix, 2), round(rate_new, 2), round(mix_old, 2)
  FROM y
)
ORDER BY o;
