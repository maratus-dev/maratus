-- The same change per department: its own average in two parts (its grades against its own average), and its part of the change of all departments
-- together (its grades' people against everybody), which adds up over the departments. A grade without people in a year has no pay there: that of the other.
WITH e AS (
  SELECT snapshot_yyyymm AS snap, department_code AS dept, CAST(grade AS INTEGER) AS grade, CAST(annualized_adjusted_basic_pay AS DOUBLE) AS pay
  FROM read_parquet('{data}/employment.parquet')
  WHERE snapshot_yyyymm IN ('202509', '202609') AND pay_plan_code = 'GS' AND work_schedule_code = 'F'
    AND try_cast(annualized_adjusted_basic_pay AS DOUBLE) > 0 AND try_cast(grade AS INTEGER) IS NOT NULL
), c AS (
  SELECT dept, grade, count(*) FILTER (WHERE snap = '202509') AS n0, count(*) FILTER (WHERE snap = '202609') AS n1,
         coalesce(sum(pay) FILTER (WHERE snap = '202509'), 0) AS t0, coalesce(sum(pay) FILTER (WHERE snap = '202609'), 0) AS t1
  FROM e GROUP BY 1, 2
), w AS (           -- each department, and all of them (the row TOTAL), split by its grades
  SELECT dept, grade, n0, n1, t0, t1 FROM c
  UNION ALL SELECT 'TOTAL', grade, sum(n0), sum(n1), sum(t0), sum(t1) FROM c GROUP BY grade
), own AS (
  SELECT *, sum(n0) OVER d AS all0, sum(n1) OVER d AS all1, sum(t0) OVER d AS paid0, sum(t1) OVER d AS paid1 FROM w WINDOW d AS (PARTITION BY dept)
), every AS (
  SELECT *, sum(n0) OVER () AS all0, sum(n1) OVER () AS all1, sum(t0) OVER () AS paid0, sum(t1) OVER () AS paid1 FROM c
), two AS (SELECT 'own' AS kind, * FROM own UNION ALL SELECT 'all', * FROM every), parts AS (
  SELECT kind, dept, n1, paid1 / nullif(all1, 0) - paid0 / nullif(all0, 0) AS change, n0 / nullif(all0, 0) AS s0, n1 / nullif(all1, 0) AS s1,
         coalesce(t0 / nullif(n0, 0), t1 / nullif(n1, 0)) AS p0, coalesce(t1 / nullif(n1, 0), t0 / nullif(n0, 0)) AS p1,
         (paid0 / nullif(all0, 0) + paid1 / nullif(all1, 0)) / 2 AS mean
  FROM two
), s AS (
  SELECT kind, dept, sum(n1)::BIGINT AS n1, any_value(change) AS change, sum((p1 - p0) * (s0 + s1) / 2) AS rate, sum((s1 - s0) * ((p0 + p1) / 2 - mean)) AS mix
  FROM parts GROUP BY 1, 2
  UNION ALL SELECT 'all', 'TOTAL', NULL, NULL, sum((p1 - p0) * (s0 + s1) / 2), sum((s1 - s0) * ((p0 + p1) / 2 - mean)) FROM parts WHERE kind = 'all'
)
SELECT o.dept AS department_code, o.n1 AS n_2026_09, round(o.change, 2) AS change, round(o.rate, 2) AS rate_effect, round(o.mix, 2) AS mix_effect,
       round(a.rate, 2) AS rate_of_all, round(a.mix, 2) AS mix_of_all
FROM s o JOIN s a ON o.dept = a.dept AND o.kind = 'own' AND a.kind = 'all'
ORDER BY o.n1 DESC;
