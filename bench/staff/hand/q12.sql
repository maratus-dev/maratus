-- Average annual adjusted basic pay of full-time staff by department at 2026-09; no figure where under half is published.
WITH e AS (
  SELECT department_code, department, nullif(try_cast(annualized_adjusted_basic_pay AS DOUBLE), 0) AS pay
  FROM read_parquet('{data}/employment.parquet')
  WHERE snapshot_yyyymm = '202609' AND work_schedule_code = 'F'
), g AS (
  SELECT department_code, max(department) AS department, count(*) AS full_time, count(pay) AS with_pay,
         avg(pay) AS mean_pay, median(pay) AS median_pay
  FROM e GROUP BY ROLLUP (department_code)
)
SELECT coalesce(department_code, 'TOTAL') AS department_code,
       CASE WHEN department_code IS NULL THEN 'ALL DEPARTMENTS' ELSE department END AS department,
       full_time, with_pay, round(100.0 * with_pay / full_time, 1) AS pay_published_pct,
       CASE WHEN 2 * with_pay >= full_time THEN round(mean_pay) END AS average_pay,
       CASE WHEN 2 * with_pay >= full_time THEN round(median_pay) END AS median_pay
FROM g
WHERE full_time >= 5000
ORDER BY (department_code IS NULL) DESC, full_time DESC, 1;
