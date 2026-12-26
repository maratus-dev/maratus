WITH ev AS (
    SELECT number,
           max(sys_updated_at) FILTER (WHERE incident_state = 'Resolved') AS last_resolved_event
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
),
i AS (
    SELECT number,
           min(opened_at) AS opened_at,
           max(resolved_at) AS resolved_at,
           arg_min(priority, (sys_mod_count, sys_updated_at, incident_state)) AS priority
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
),
r AS (
    SELECT i.number,
           i.priority,
           i.opened_at,
           coalesce(i.resolved_at, ev.last_resolved_event) AS resolved_ts
    FROM i
    LEFT JOIN ev USING (number)
    WHERE i.opened_at >= DATE '2016-04-01' AND i.opened_at < DATE '2016-05-01'
      AND coalesce(i.resolved_at, ev.last_resolved_event) IS NOT NULL
)
SELECT priority,
       count(*) AS incidents_resolved,
       round(median(epoch(resolved_ts) - epoch(opened_at)) / 3600, 2) AS median_hours,
       round(avg(epoch(resolved_ts) - epoch(opened_at)) / 3600, 2) AS mean_hours
FROM r
GROUP BY 1
ORDER BY 1;
