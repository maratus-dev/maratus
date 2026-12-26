WITH i AS (
    SELECT number,
           min(opened_at) AS opened_at,
           bool_and(made_sla) AS made_sla
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
)
SELECT count(*) AS incidents_opened,
       count(*) FILTER (WHERE NOT made_sla) AS missed_sla,
       round(count(*) FILTER (WHERE NOT made_sla) * 1.0 / count(*), 4) AS miss_share
FROM i
WHERE opened_at >= DATE '2016-04-15' AND opened_at < DATE '2016-04-16';
