WITH i AS (
    SELECT number,
           min(opened_at) AS opened_at,
           bool_and(made_sla) AS made_sla
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
),
c AS (
    SELECT number,
           made_sla,
           CASE WHEN extract(dow FROM opened_at) IN (0, 6)
                  OR extract(hour FROM opened_at) < 8
                  OR extract(hour FROM opened_at) >= 18
                THEN 'outside' ELSE 'business' END AS hours
    FROM i
    WHERE opened_at >= DATE '2016-04-01' AND opened_at < DATE '2016-05-01'
)
SELECT hours,
       count(*) AS incidents,
       count(*) FILTER (WHERE NOT made_sla) AS missed_sla,
       round(count(*) FILTER (WHERE NOT made_sla) * 1.0 / count(*), 4) AS miss_share
FROM c
GROUP BY 1
ORDER BY 1;
