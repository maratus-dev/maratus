-- Headcount at the latest quarter end (2026-09) by department, with the government total.
SELECT CASE WHEN grouping(department_code) = 1 THEN 'TOTAL' ELSE department_code END AS department_code,
       CASE WHEN grouping(department_code) = 1 THEN 'ALL DEPARTMENTS' ELSE max(department) END AS department,
       count(*) AS headcount
FROM read_parquet('{data}/employment.parquet')
WHERE snapshot_yyyymm = '202609'
GROUP BY ROLLUP (department_code)
ORDER BY grouping(department_code) DESC, headcount DESC, department_code;
