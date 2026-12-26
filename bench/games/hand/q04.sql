WITH s AS (
  SELECT CurrentJobName AS job, pid
  FROM read_parquet('{data}/job_started.parquet')
  WHERE Time_utc >= TIMESTAMP '2023-03-15' AND Time_utc < TIMESTAMP '2023-03-29')
SELECT job,
       count(*) AS starts,
       count(DISTINCT pid) AS players,
       round(count(*) * 1.0 / sum(count(*)) OVER (), 4) AS share_of_starts
FROM s
GROUP BY job
ORDER BY starts DESC, job
LIMIT 10
