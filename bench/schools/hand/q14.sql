-- Ethnic composition by school year from all three releases, one row per school and year (the latest release that has it).
WITH u AS (
  SELECT dbn, year, total_enrollment AS n, asian_1 AS a, black_1 AS b, hispanic_1 AS h, white_1 AS w, 1 AS release
  FROM read_parquet('{data}/demographics_2011_2016.parquet')
  UNION ALL
  SELECT dbn, year, total_enrollment, asian_1, black_1, hispanic_1, white_1, 2 FROM read_parquet('{data}/demographics_2013_2018.parquet')
  UNION ALL
  SELECT dbn, year, total_enrollment, asian, black, hispanic, white, 3 FROM read_parquet('{data}/demographics_2017_2022.parquet')
),
d AS (SELECT * FROM u QUALIFY row_number() OVER (PARTITION BY dbn, year ORDER BY release DESC) = 1)
SELECT year, count(*) AS schools, sum(n) AS students,
       round(100.0 * sum(a) / sum(n), 2) AS asian_pct, round(100.0 * sum(b) / sum(n), 2) AS black_pct,
       round(100.0 * sum(h) / sum(n), 2) AS hispanic_pct, round(100.0 * sum(w) / sum(n), 2) AS white_pct,
       round(100.0 * (sum(n) - sum(a) - sum(b) - sum(h) - sum(w)) / sum(n), 2) AS other_or_missing_pct
FROM d GROUP BY year ORDER BY year
