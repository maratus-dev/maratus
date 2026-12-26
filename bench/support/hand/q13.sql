WITH ev AS (
    SELECT number,
           max(sys_updated_at) FILTER (WHERE incident_state = 'Resolved') AS last_resolved_event
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
),
i AS (
    SELECT number,
           min(opened_at) AS opened_at,
           max(resolved_at) AS resolved_at,
           max(closed_at) AS closed_at
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
),
months AS (
    SELECT * FROM (VALUES (DATE '2016-03-01'), (DATE '2016-04-01'), (DATE '2016-05-01')) t(month_start)
)
SELECT strftime(m.month_start, '%Y-%m') AS month,
       (SELECT count(*) FROM i
        WHERE i.opened_at >= m.month_start AND i.opened_at < m.month_start + INTERVAL 1 MONTH) AS opened,
       (SELECT count(*) FROM i LEFT JOIN ev USING (number)
        WHERE coalesce(i.resolved_at, ev.last_resolved_event) >= m.month_start
          AND coalesce(i.resolved_at, ev.last_resolved_event) < m.month_start + INTERVAL 1 MONTH) AS resolved,
       (SELECT count(*) FROM i
        WHERE i.closed_at >= m.month_start AND i.closed_at < m.month_start + INTERVAL 1 MONTH) AS closed
FROM months m
ORDER BY 1;
