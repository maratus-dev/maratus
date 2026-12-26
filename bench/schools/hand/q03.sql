-- Year to date through 31 January, 2018-19 against 2017-18, community districts 01-32.
WITH a AS (
  SELECT substr(school, 1, 2) AS district, 'prior' AS y, present, absent
  FROM read_parquet('{data}/attendance_2015_2018.parquet') WHERE schoolyear = 20172018 AND date <= DATE '2018-01-31'
  UNION ALL
  SELECT substr(school_dbn, 1, 2), 'this', present, absent
  FROM read_parquet('{data}/attendance_2018_2019.parquet') WHERE date <= 20190131
)
SELECT district,
       round(100.0 * sum(present) FILTER (WHERE y = 'this') / sum(present + absent) FILTER (WHERE y = 'this'), 2) AS ytd_2018_19,
       round(100.0 * sum(present) FILTER (WHERE y = 'prior') / sum(present + absent) FILTER (WHERE y = 'prior'), 2) AS ytd_2017_18,
       round(100.0 * sum(present) FILTER (WHERE y = 'this') / sum(present + absent) FILTER (WHERE y = 'this')
           - 100.0 * sum(present) FILTER (WHERE y = 'prior') / sum(present + absent) FILTER (WHERE y = 'prior'), 2) AS change_points
FROM a WHERE district <= '32' GROUP BY district ORDER BY district
