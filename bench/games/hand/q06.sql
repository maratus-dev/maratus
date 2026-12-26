WITH w AS (
  SELECT date_trunc('week', Time_utc)::DATE AS week_start,
         count(DISTINCT pid) AS wau, count(*) AS sessions
  FROM read_parquet('{data}/player_logged_in.parquet')
  WHERE Time_utc >= TIMESTAMP '2023-01-30' AND Time_utc < TIMESTAMP '2023-03-27'
  GROUP BY 1),
js AS (
  SELECT date_trunc('week', Time_utc)::DATE AS week_start, count(*) AS job_starts
  FROM read_parquet('{data}/job_started.parquet')
  WHERE Time_utc >= TIMESTAMP '2023-01-30' AND Time_utc < TIMESTAMP '2023-03-27'
  GROUP BY 1),
jc AS (
  SELECT date_trunc('week', Time_utc)::DATE AS week_start, count(*) AS job_completions
  FROM (
    SELECT DISTINCT pid, Time_utc, LastJobCompleted
    FROM read_parquet('{data}/job_completed.parquet')
    WHERE Time_utc >= TIMESTAMP '2023-01-30' AND Time_utc < TIMESTAMP '2023-03-27')
  GROUP BY 1),
ip AS (
  SELECT date_trunc('week', Time_utc)::DATE AS week_start, count(*) AS purchases
  FROM read_parquet('{data}/item_purchased.parquet')
  WHERE Time_utc >= TIMESTAMP '2023-01-30' AND Time_utc < TIMESTAMP '2023-03-27'
  GROUP BY 1)
SELECT w.week_start,
       w.wau,
       w.sessions,
       coalesce(js.job_starts, 0) AS job_starts,
       coalesce(jc.job_completions, 0) AS job_completions,
       coalesce(ip.purchases, 0) AS purchases
FROM w
LEFT JOIN js USING (week_start)
LEFT JOIN jc USING (week_start)
LEFT JOIN ip USING (week_start)
ORDER BY w.week_start
