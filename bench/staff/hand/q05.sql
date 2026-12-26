-- Where people work: headcount by duty-station state at 2026-09; withheld locations are a line of their own.
WITH h AS (
  SELECT coalesce(duty_station_state, '(empty)') AS state, count(*) AS headcount
  FROM read_parquet('{data}/employment.parquet')
  WHERE snapshot_yyyymm = '202609'
  GROUP BY 1
)
SELECT state, headcount,
       round(100.0 * headcount / sum(headcount) OVER (), 2) AS pct_of_all,
       CASE WHEN state NOT IN ('REDACTED', '(empty)', 'INVALID', 'NO DATA REPORTED')
            THEN round(100.0 * headcount / sum(headcount) FILTER (WHERE state NOT IN ('REDACTED', '(empty)', 'INVALID', 'NO DATA REPORTED')) OVER (), 2)
       END AS pct_of_located
FROM h
ORDER BY headcount DESC, state
LIMIT 15;
