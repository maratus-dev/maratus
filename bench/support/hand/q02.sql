WITH ev AS (
    SELECT number, sys_updated_at, incident_state,
           lag(incident_state) OVER (
               PARTITION BY number
               ORDER BY sys_mod_count, sys_updated_at, incident_state
           ) AS prev_state
    FROM read_parquet('{data}/incident_event_log.parquet')
)
SELECT sys_updated_at::DATE AS day,
       count(*) AS resolutions,
       count(DISTINCT number) AS incidents_resolved
FROM ev
WHERE incident_state = 'Resolved'
  AND coalesce(prev_state, '') <> 'Resolved'
  AND sys_updated_at >= TIMESTAMP '2016-04-11 00:00:00'
  AND sys_updated_at < TIMESTAMP '2016-04-18 00:00:00'
GROUP BY 1
ORDER BY 1;
