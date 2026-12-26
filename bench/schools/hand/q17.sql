-- Beating the odds, math 2019: each school against the 40 schools of the same grade type with the nearest Economic Need Index.
-- Every school as near as the 40th is a peer (until 23 Dec 2026 row_number cut such ties by the code of the school).
WITH t AS (
  SELECT geographic_division AS dbn, any_value(school_name) AS school_name,
         max(number_tested) FILTER (WHERE grade = 'All Grades') AS n,
         max(try_cast(num_level_3_and_4 AS INTEGER)) FILTER (WHERE grade = 'All Grades') AS p,
         bool_or(grade = '3') AS has3, bool_or(grade = '6') AS has6
  FROM read_parquet('{data}/math_2013_2023.parquet')
  WHERE report_category = 'School' AND student_category = 'All Students' AND year = 2019 GROUP BY 1
),
e AS (
  SELECT dbn, CASE WHEN economic_need_index LIKE 'Above%' THEN 95.0 ELSE try_cast(replace(economic_need_index, '%', '') AS DOUBLE) END AS eni
  FROM read_parquet('{data}/demographics_2017_2022.parquet') WHERE year = '2018-19'
),
s AS (
  SELECT t.dbn, t.school_name, t.n, t.p, e.eni,
         CASE WHEN has3 AND has6 THEN 'K-8' WHEN has3 THEN 'elementary' ELSE 'middle' END AS kind
  FROM t JOIN e USING (dbn) WHERE t.n >= 50 AND t.p IS NOT NULL
),
peers AS (
  SELECT x.dbn, y.n, y.p,
         rank() OVER (PARTITION BY x.dbn ORDER BY round(abs(x.eni - y.eni), 3)) AS k
  FROM s x JOIN s y ON x.kind = y.kind AND x.dbn <> y.dbn
),
g AS (SELECT dbn, sum(p) AS pp, sum(n) AS pn FROM peers WHERE k <= 40 GROUP BY dbn)
SELECT s.dbn, s.school_name, s.kind, s.eni, s.n AS tested, round(100.0 * s.p / s.n, 1) AS pct,
       round(100.0 * g.pp / g.pn, 1) AS peers_pct, round(100.0 * s.p / s.n - 100.0 * g.pp / g.pn, 1) AS above_peers
FROM s JOIN g USING (dbn) ORDER BY 1.0 * s.p / s.n - 1.0 * g.pp / g.pn DESC, s.dbn LIMIT 15
