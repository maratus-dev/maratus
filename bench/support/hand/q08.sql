WITH ev AS (
    SELECT number,
           max(sys_updated_at) FILTER (WHERE incident_state = 'Resolved') AS last_resolved_event
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
),
i AS (
    SELECT number,
           max(resolved_at) AS resolved_at,
           max(closed_at) AS closed_at
    FROM read_parquet('{data}/incident_event_log.parquet')
    GROUP BY 1
),
r AS (
    SELECT i.number,
           coalesce(i.resolved_at, ev.last_resolved_event) AS resolved_ts,
           i.closed_at
    FROM i
    LEFT JOIN ev USING (number)
)
SELECT count(*) AS resolved_incidents,
       round(median(epoch(closed_at) - epoch(resolved_ts)) / 86400, 2) AS median_days,
       round(avg(epoch(closed_at) - epoch(resolved_ts)) / 86400, 2) AS mean_days,
       round(count(*) FILTER (WHERE epoch(closed_at) - epoch(resolved_ts) < 5 * 86400) * 1.0 / count(*), 4) AS share_lt_5d,
       round(count(*) FILTER (WHERE epoch(closed_at) - epoch(resolved_ts) >= 5 * 86400
                              AND epoch(closed_at) - epoch(resolved_ts) <= 6 * 86400) * 1.0 / count(*), 4) AS share_5_to_6d,
       round(count(*) FILTER (WHERE epoch(closed_at) - epoch(resolved_ts) > 6 * 86400) * 1.0 / count(*), 4) AS share_gt_6d
FROM r
WHERE resolved_ts >= TIMESTAMP '2016-04-01 00:00:00'
  AND resolved_ts < TIMESTAMP '2016-05-01 00:00:00';
