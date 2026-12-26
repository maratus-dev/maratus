WITH i AS (
    SELECT number,
           min(opened_at) AS opened_at,
           arg_min(priority, (sys_mod_count, sys_updated_at, incident_state)) AS priority_at_opening,
           arg_max(priority, (sys_mod_count, sys_updated_at, incident_state)) AS priority_final
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
)
SELECT priority_at_opening,
       priority_final,
       count(*) AS incidents
FROM i
WHERE opened_at >= DATE '2016-04-01' AND opened_at < DATE '2016-05-01'
  AND priority_at_opening <> priority_final
GROUP BY 1, 2
ORDER BY 3 DESC, 1, 2;
