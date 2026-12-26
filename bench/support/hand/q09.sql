WITH i AS (
    SELECT number,
           min(opened_at) AS opened_at,
           bool_and(made_sla) AS made_sla,
           max(reassignment_count) AS reassignment_count
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
)
SELECT CASE WHEN reassignment_count = 0 THEN '0'
            WHEN reassignment_count = 1 THEN '1'
            WHEN reassignment_count BETWEEN 2 AND 3 THEN '2-3'
            ELSE '4+' END AS reassignments,
       count(*) AS incidents,
       count(*) FILTER (WHERE NOT made_sla) AS missed_sla,
       round(count(*) FILTER (WHERE NOT made_sla) * 1.0 / count(*), 4) AS miss_share
FROM i
WHERE opened_at >= DATE '2016-04-01' AND opened_at < DATE '2016-05-01'
GROUP BY 1
ORDER BY 1;
