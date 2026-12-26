WITH numbered AS (
    SELECT number,
           opened_at,
           priority,
           made_sla,
           row_number() OVER (
               PARTITION BY number
               ORDER BY sys_mod_count, sys_updated_at, incident_state
           ) AS rn,
           count(*) OVER (PARTITION BY number) AS n_rows
    FROM read_parquet('{data}/incident_event_log.parquet')
),
incidents AS (
    SELECT number,
           max(opened_at) AS opened_at,
           max(priority) FILTER (WHERE rn = 1) AS priority,
           max(made_sla) FILTER (WHERE rn = n_rows) AS made_sla
    FROM numbered
    GROUP BY number
),
rows_out AS (
    SELECT priority,
           count(*) AS incidents,
           count(*) FILTER (WHERE NOT made_sla) AS missed_sla,
           0 AS ord
    FROM incidents
    WHERE opened_at >= DATE '2016-04-01' AND opened_at < DATE '2016-05-01'
    GROUP BY 1
    UNION ALL
    SELECT 'All',
           count(*),
           count(*) FILTER (WHERE NOT made_sla),
           1
    FROM incidents
    WHERE opened_at >= DATE '2016-04-01' AND opened_at < DATE '2016-05-01'
)
SELECT priority,
       incidents,
       missed_sla,
       round(missed_sla * 1.0 / incidents, 4) AS miss_share
FROM rows_out
ORDER BY ord, priority;
