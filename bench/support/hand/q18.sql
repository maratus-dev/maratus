WITH ev AS (
    SELECT number, sys_updated_at, incident_state,
           lead(sys_updated_at) OVER (
               PARTITION BY number
               ORDER BY sys_mod_count, sys_updated_at, incident_state
           ) AS next_at
    FROM read_parquet('{data}/incident_event_log.parquet')
),
sp AS (
    SELECT number,
           sum(epoch(next_at) - epoch(sys_updated_at))
               FILTER (WHERE incident_state = 'Awaiting User Info') AS seconds_waiting
    FROM ev
    GROUP BY 1
),
i AS (
    SELECT number,
           min(opened_at) AS opened_at,
           arg_min(priority, (sys_mod_count, sys_updated_at, incident_state)) AS priority
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
)
SELECT priority,
       count(*) AS incidents_opened,
       count(*) FILTER (WHERE sp.seconds_waiting > 0) AS entered_waiting,
       round(median(sp.seconds_waiting / 3600) FILTER (WHERE sp.seconds_waiting > 0), 2) AS median_hours_per_waiting_incident,
       round(avg(sp.seconds_waiting / 3600) FILTER (WHERE sp.seconds_waiting > 0), 2) AS mean_hours_per_waiting_incident
FROM i
LEFT JOIN sp USING (number)
WHERE opened_at >= DATE '2016-04-01' AND opened_at < DATE '2016-05-01'
GROUP BY 1
ORDER BY 1;
