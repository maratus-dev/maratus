WITH i AS (
    SELECT number,
           min(opened_at) AS opened_at,
           bool_and(made_sla) AS made_sla,
           arg_max(assignment_group, (sys_mod_count, sys_updated_at, incident_state)) AS resolving_group
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
)
SELECT resolving_group,
       count(*) AS incidents,
       count(*) FILTER (WHERE NOT made_sla) AS missed_sla,
       round(count(*) FILTER (WHERE NOT made_sla) * 1.0 / count(*), 4) AS miss_share
FROM i
WHERE opened_at >= DATE '2016-04-01' AND opened_at < DATE '2016-05-01'
  AND resolving_group <> '?'
GROUP BY 1
HAVING count(*) >= 50
ORDER BY miss_share DESC, incidents DESC, resolving_group
LIMIT 10;
