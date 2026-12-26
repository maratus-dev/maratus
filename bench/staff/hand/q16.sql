-- Changes of the organisation between 2024-09 and 2026-09: sub-element codes gone, new, or renamed in place.
WITH t AS (
  SELECT agency_subelement_code AS code, snapshot_yyyymm AS snap, max(agency_subelement) AS name, max(department_code) AS department_code, count(*) AS n
  FROM read_parquet('{data}/employment.parquet')
  WHERE snapshot_yyyymm IN ('202409', '202609')
  GROUP BY 1, 2
), j AS (
  SELECT code, coalesce(n.department_code, o.department_code) AS department_code, o.name AS name_2024_09, n.name AS name_2026_09,
         coalesce(o.n, 0) AS headcount_2024_09, coalesce(n.n, 0) AS headcount_2026_09
  FROM (SELECT * FROM t WHERE snap = '202409') o FULL JOIN (SELECT * FROM t WHERE snap = '202609') n USING (code)
)
SELECT CASE WHEN headcount_2026_09 = 0 THEN 'gone' WHEN headcount_2024_09 = 0 THEN 'new' ELSE 'renamed' END AS status,
       code, department_code, name_2024_09, name_2026_09, headcount_2024_09, headcount_2026_09
FROM j
WHERE name_2024_09 IS DISTINCT FROM name_2026_09
ORDER BY status, greatest(headcount_2024_09, headcount_2026_09) DESC, code;
