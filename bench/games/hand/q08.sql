WITH st AS (
  SELECT CurrentJobName AS job, count(DISTINCT pid) AS starters
  FROM read_parquet('{data}/job_started.parquet')
  WHERE CurrentGameMode = 'Career'
  GROUP BY 1),
co AS (
  SELECT LastJobCompleted AS job, count(DISTINCT pid) AS completers
  FROM read_parquet('{data}/job_completed.parquet')
  WHERE CurrentGameMode = 'Career'
  GROUP BY 1)
SELECT coalesce(st.job, co.job) AS job,
       coalesce(st.starters, 0) AS starters,
       coalesce(co.completers, 0) AS completers,
       round(coalesce(co.completers, 0) * 1.0 / nullif(st.starters, 0), 4) AS completion_rate
FROM st FULL OUTER JOIN co USING (job)
ORDER BY completion_rate ASC NULLS LAST, job
