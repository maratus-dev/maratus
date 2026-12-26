WITH ev AS (
    SELECT number, sys_updated_at, incident_state, sys_mod_count
    FROM read_parquet('{data}/incident_event_log.parquet')
),
last_before AS (
    SELECT number,
           arg_max(incident_state, (sys_mod_count, sys_updated_at)) AS state
    FROM ev
    WHERE sys_updated_at <= TIMESTAMP '2016-04-15 23:59:59'
    GROUP BY 1
),
opened AS (
    SELECT number, min(opened_at) AS opened_at
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
)
SELECT l.state, count(*) AS incidents
FROM opened o
JOIN last_before l USING (number)
WHERE o.opened_at <= TIMESTAMP '2016-04-15 23:59:59'
  AND l.state <> 'Closed'
GROUP BY 1
ORDER BY 2 DESC, 1;
