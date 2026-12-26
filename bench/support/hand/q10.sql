WITH ev AS (
    SELECT number,
           max(sys_updated_at) FILTER (WHERE incident_state = 'Resolved') AS last_resolved_event
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
),
i AS (
    SELECT number,
           max(resolved_at) AS resolved_at,
           max(reopen_count) AS reopen_count
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
),
r AS (
    SELECT i.number, i.reopen_count
    FROM i
    LEFT JOIN ev USING (number)
    WHERE coalesce(i.resolved_at, ev.last_resolved_event) >= TIMESTAMP '2016-04-01 00:00:00'
      AND coalesce(i.resolved_at, ev.last_resolved_event) < TIMESTAMP '2016-05-01 00:00:00'
)
SELECT count(*) AS resolved_incidents,
       count(*) FILTER (WHERE reopen_count > 0) AS reopened,
       round(count(*) FILTER (WHERE reopen_count > 0) * 1.0 / count(*), 4) AS reopen_share,
       max(reopen_count) AS max_reopens
FROM r;
