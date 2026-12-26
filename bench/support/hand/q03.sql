WITH pri(priority) AS (
    VALUES ('1 - Critical'), ('2 - High'), ('3 - Moderate'), ('4 - Low')
),
firsts AS (
    SELECT number,
           min(opened_at) AS opened_at,
           arg_min(priority, (sys_mod_count, sys_updated_at, incident_state)) AS priority_at_opening
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
),
counts AS (
    SELECT priority_at_opening AS priority, count(*) AS incidents
    FROM firsts
    WHERE opened_at >= DATE '2016-04-15' AND opened_at < DATE '2016-04-16'
    GROUP BY 1
)
SELECT p.priority, coalesce(c.incidents, 0) AS incidents
FROM pri p
LEFT JOIN counts c ON c.priority = p.priority
ORDER BY p.priority;
