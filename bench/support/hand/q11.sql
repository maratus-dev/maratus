WITH ev AS (
    SELECT number, incident_state,
           lag(incident_state) OVER (
               PARTITION BY number
               ORDER BY sys_mod_count, sys_updated_at, incident_state
           ) AS prev_state
    FROM read_parquet('{data}/incident_event_log.parquet')
),
entered AS (
    SELECT DISTINCT number, incident_state
    FROM ev
    WHERE incident_state LIKE 'Awaiting %'
      AND coalesce(prev_state, '') <> incident_state
),
apr AS (
    SELECT DISTINCT number
    FROM read_parquet('{data}/incident_event_log.parquet')
    WHERE opened_at >= DATE '2016-04-01' AND opened_at < DATE '2016-05-01'
),
total AS (SELECT count(*) AS n FROM apr),
by_state AS (
    SELECT e.incident_state AS state, count(DISTINCT e.number) AS incidents
    FROM entered e
    JOIN apr a USING (number)
    GROUP BY 1
)
SELECT * FROM (
SELECT state,
       incidents,
       round(incidents * 1.0 / (SELECT n FROM total), 4) AS share_of_opened
FROM by_state
UNION ALL
SELECT 'Any awaiting state',
       count(DISTINCT e.number),
       round(count(DISTINCT e.number) * 1.0 / (SELECT n FROM total), 4)
FROM entered e
JOIN apr a USING (number)
) AS states
ORDER BY CASE WHEN state = 'Any awaiting state' THEN 0 ELSE 1 END, state;
