WITH ev AS (
  SELECT CurrentJobName AS job, pid, 's' AS ev
  FROM read_parquet('{data}/job_started.parquet')
  WHERE CurrentGameMode = 'Career'
  UNION ALL
  SELECT LastJobCompleted AS job, pid, 'c' AS ev
  FROM read_parquet('{data}/job_completed.parquet')
  WHERE CurrentGameMode = 'Career')
SELECT job,
       count(DISTINCT pid) FILTER (WHERE ev = 's') AS starters,
       count(DISTINCT pid) FILTER (WHERE ev = 'c') AS completers,
       round(count(DISTINCT pid) FILTER (WHERE ev = 'c') * 1.0
             / nullif(count(DISTINCT pid) FILTER (WHERE ev = 's'), 0), 4) AS completion_rate
FROM ev
GROUP BY job
ORDER BY completion_rate ASC NULLS LAST, job
