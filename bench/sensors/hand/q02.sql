WITH ev AS (
  SELECT DISTINCT turbine, "Timestamp start" AS s, "Timestamp end" AS e, Message
  FROM read_parquet('{data}/status.parquet')
  WHERE Status = 'Stop' AND "Timestamp end" IS NOT NULL
    AND "Timestamp start" < TIMESTAMP '2022-12-15 00:00:00'
    AND "Timestamp end"   > TIMESTAMP '2022-12-14 00:00:00'
),
c AS (
  SELECT turbine, Message,
         epoch(least(e, TIMESTAMP '2022-12-15 00:00:00')) -
         epoch(greatest(s, TIMESTAMP '2022-12-14 00:00:00')) AS dur_sec
  FROM ev
)
SELECT turbine,
       count(*) AS stop_events,
       round(sum(dur_sec) / 60.0, 1) AS stop_minutes,
       round(sum(dur_sec) / 3600.0, 2) AS stop_hours,
       string_agg(DISTINCT Message, '; ') AS reason
FROM c
GROUP BY turbine
ORDER BY turbine;
