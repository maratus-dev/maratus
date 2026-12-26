WITH ev AS (
    SELECT number, assignment_group, sys_updated_at,
           lag(assignment_group) OVER (
               PARTITION BY number
               ORDER BY sys_mod_count, sys_updated_at, incident_state
           ) AS prev_group
    FROM read_parquet('{data}/incident_event_log.parquet')
)
SELECT prev_group AS from_group,
       assignment_group AS to_group,
       count(*) AS handovers
FROM ev
WHERE prev_group IS NOT NULL
  AND prev_group <> assignment_group
  AND prev_group <> '?'
  AND assignment_group <> '?'
  AND sys_updated_at >= TIMESTAMP '2016-04-01 00:00:00'
  AND sys_updated_at < TIMESTAMP '2016-05-01 00:00:00'
GROUP BY 1, 2
ORDER BY 3 DESC, 1, 2
LIMIT 10;
