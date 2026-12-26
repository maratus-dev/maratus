-- Enrolment by district, 2017-18 to 2021-22. A release leaves out schools closed before it was made, so 2017-18 is
-- taken from the 2013-2018 and 2017-2022 releases together, one row per school (the later release wins). 84 = charter.
WITH u AS (
  SELECT dbn, year, total_enrollment AS n, 2 AS release FROM read_parquet('{data}/demographics_2013_2018.parquet') WHERE year = '2017-18'
  UNION ALL
  SELECT dbn, year, total_enrollment, 3 FROM read_parquet('{data}/demographics_2017_2022.parquet')
),
d AS (
  SELECT substr(dbn, 1, 2) AS district, year, n FROM u
  QUALIFY row_number() OVER (PARTITION BY dbn, year ORDER BY release DESC) = 1
)
SELECT CASE WHEN grouping(district) = 1 THEN 'CITY' ELSE district END AS district,
       sum(n) FILTER (WHERE year = '2017-18') AS y2017_18, sum(n) FILTER (WHERE year = '2019-20') AS y2019_20,
       sum(n) FILTER (WHERE year = '2021-22') AS y2021_22,
       sum(n) FILTER (WHERE year = '2021-22') - sum(n) FILTER (WHERE year = '2017-18') AS change,
       round(100.0 * sum(n) FILTER (WHERE year = '2021-22') / sum(n) FILTER (WHERE year = '2017-18') - 100, 1) AS change_pct
FROM d GROUP BY GROUPING SETS ((district), ()) ORDER BY grouping(d.district), 1
