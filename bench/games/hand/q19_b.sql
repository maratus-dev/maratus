WITH comp AS (
  SELECT DISTINCT pid, Time_utc, LastJobCompleted AS job
  FROM read_parquet('{data}/job_completed.parquet')
  WHERE CurrentGameMode = 'Career'),
ent AS (
  SELECT pid, Time_utc, CurrentJobName AS job
  FROM read_parquet('{data}/job_started.parquet')
  WHERE CurrentGameMode = 'Career'
  UNION ALL
  SELECT pid, Time_utc, CurrentJobName AS job
  FROM read_parquet('{data}/job_resumed.parquet')),
matched AS (
  SELECT comp.job, comp.pid, comp.Time_utc, ent.Time_utc AS enter_time
  FROM comp
  LEFT JOIN ent
    ON comp.pid = ent.pid AND comp.job = ent.job AND ent.Time_utc <= comp.Time_utc
  QUALIFY row_number() OVER (
    PARTITION BY comp.pid, comp.Time_utc, comp.job
    ORDER BY ent.Time_utc DESC) = 1),
j AS (
  SELECT job, date_diff('second', enter_time, Time_utc) / 60.0 AS minutes
  FROM matched
  WHERE enter_time IS NOT NULL)
SELECT job,
       count(*) AS completed_jobs,
       round(median(minutes), 1) AS median_minutes,
       round(quantile_cont(minutes, 0.9), 1) AS p90_minutes
FROM j
WHERE minutes BETWEEN 0 AND 1440
GROUP BY job
ORDER BY median_minutes DESC, job
LIMIT 10
