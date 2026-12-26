-- ADA and ADM by district, 2018-19: each school's totals over its own reported days, then summed.
WITH s AS (
  SELECT school_dbn AS dbn, count(*) AS days, sum(present) AS p, sum(enrolled) AS e
  FROM read_parquet('{data}/attendance_2018_2019.parquet') GROUP BY school_dbn HAVING count(*) >= 90
)
SELECT CASE WHEN grouping(substr(dbn, 1, 2)) = 1 THEN 'CITY' ELSE substr(dbn, 1, 2) END AS district,
       count(*) AS schools, round(sum(1.0 * e / days), 0) AS adm, round(sum(1.0 * p / days), 0) AS ada,
       round(100.0 * sum(1.0 * p / days) / sum(1.0 * e / days), 2) AS ada_to_adm
FROM s GROUP BY GROUPING SETS ((substr(dbn, 1, 2)), ()) ORDER BY grouping(substr(dbn, 1, 2)), district
