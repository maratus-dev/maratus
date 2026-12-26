WITH ev AS (
    SELECT number, sys_updated_at, incident_state
    FROM read_parquet('{data}/incident_event_log.parquet')
),
worked AS (
    SELECT number,
           min(sys_updated_at) FILTER (
               WHERE incident_state IN ('Active', 'Awaiting User Info', 'Awaiting Vendor',
                                        'Awaiting Problem', 'Awaiting Evidence')
           ) AS first_worked_at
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
       count(worked.first_worked_at) AS picked_up,
       count(*) FILTER (WHERE worked.first_worked_at IS NULL) AS never_picked_up,
       round(median(epoch(worked.first_worked_at) - epoch(opened_at)) / 60, 1) AS median_minutes_to_pickup
FROM i
LEFT JOIN worked USING (number)
WHERE opened_at >= DATE '2016-04-01' AND opened_at < DATE '2016-05-01'
GROUP BY 1
ORDER BY 1;
