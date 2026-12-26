WITH firsts AS (
    SELECT number,
           min(opened_at) AS opened_at,
           arg_min(assignment_group, (sys_mod_count, sys_updated_at, incident_state)) AS first_group
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
)
SELECT first_group AS assignment_group, count(*) AS incidents
FROM firsts
WHERE opened_at >= DATE '2016-04-15' AND opened_at < DATE '2016-04-16'
  AND first_group <> '?'
GROUP BY 1
ORDER BY 2 DESC, 1
LIMIT 10;
