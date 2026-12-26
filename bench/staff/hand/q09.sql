-- Average length of federal service by department, 2026-09 against 2025-09, counted from the service computation date.
-- The published length_of_service_years column changes its method between those two files, so it is not used.
WITH e AS (
  SELECT snapshot_yyyymm AS snap, department_code, department,
         date_diff('day', try_cast(service_computation_date_leave AS DATE), last_day(strptime(snapshot_yyyymm, '%Y%m')::DATE)) / 365.25 AS los
  FROM read_parquet('{data}/employment.parquet')
  WHERE snapshot_yyyymm IN ('202509', '202609')
), g AS (
  SELECT department_code, max(department) AS department,
         count(*) FILTER (WHERE snap = '202609') AS headcount_2026_09,
         avg(los) FILTER (WHERE snap = '202509') AS los_2025_09,
         avg(los) FILTER (WHERE snap = '202609') AS los_2026_09,
         median(los) FILTER (WHERE snap = '202609') AS median_2026_09
  FROM e GROUP BY ROLLUP (department_code)
)
SELECT coalesce(department_code, 'TOTAL') AS department_code,
       CASE WHEN department_code IS NULL THEN 'ALL DEPARTMENTS' ELSE department END AS department,
       headcount_2026_09, round(los_2025_09, 2) AS avg_los_2025_09, round(los_2026_09, 2) AS avg_los_2026_09,
       round(median_2026_09, 1) AS median_los_2026_09
FROM g
WHERE headcount_2026_09 >= 5000
ORDER BY (department_code IS NULL) DESC, headcount_2026_09 DESC, 1;
