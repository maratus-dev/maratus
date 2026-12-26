WITH i AS (
    SELECT number,
           min(opened_at) AS opened_at,
           bool_and(made_sla) AS made_sla,
           arg_min(priority, (sys_mod_count, sys_updated_at, incident_state)) AS priority
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
),
by_priority AS (
    SELECT priority,
           count(*) AS incidents,
           count(*) FILTER (WHERE NOT made_sla) AS missed_sla
    FROM i
    WHERE opened_at >= DATE '2016-04-01' AND opened_at < DATE '2016-05-01'
    GROUP BY 1
),
all_rows AS (
    SELECT 'All' AS priority,
           count(*) AS incidents,
           count(*) FILTER (WHERE NOT made_sla) AS missed_sla
    FROM i
    WHERE opened_at >= DATE '2016-04-01' AND opened_at < DATE '2016-05-01'
)
SELECT priority,
       incidents,
       missed_sla,
       round(missed_sla * 1.0 / incidents, 4) AS miss_share
FROM (
    SELECT priority, incidents, missed_sla, 0 AS ord FROM by_priority
    UNION ALL
    SELECT priority, incidents, missed_sla, 1 AS ord FROM all_rows
) t
ORDER BY ord, priority;
