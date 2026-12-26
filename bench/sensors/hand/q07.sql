WITH ev AS (
  SELECT DISTINCT turbine, "Timestamp start" AS s, "Timestamp end" AS e, Message
  FROM read_parquet('{data}/status.parquet')
  WHERE Status = 'Stop' AND "Timestamp end" IS NOT NULL
    AND "Timestamp start" < TIMESTAMP '2022-03-21 00:00:00'
    AND "Timestamp end"   > TIMESTAMP '2022-03-14 00:00:00'
),
c AS (
  SELECT turbine, Message,
         greatest(s, TIMESTAMP '2022-03-14 00:00:00') AS cs,
         least(e, TIMESTAMP '2022-03-21 00:00:00') AS ce
  FROM ev
),
o AS (
  SELECT turbine, cs AS s, ce AS e,
         max(ce) OVER (PARTITION BY turbine ORDER BY cs, ce ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS pm
  FROM c
),
g AS (
  SELECT turbine, s, e,
         sum(CASE WHEN s > coalesce(pm, s) THEN 1 ELSE 0 END)
           OVER (PARTITION BY turbine ORDER BY s, e ROWS UNBOUNDED PRECEDING) AS grp
  FROM o
),
m AS (
  SELECT turbine, grp, min(s) AS ms, max(e) AS me
  FROM g
  GROUP BY turbine, grp
),
un AS (
  SELECT turbine, sum(epoch(me) - epoch(ms)) / 3600.0 AS downtime_hours
  FROM m
  GROUP BY turbine
),
evs AS (
  SELECT turbine,
         count(*) AS stop_events,
         max(epoch(ce) - epoch(cs)) / 3600.0 AS longest_stop_hours,
         arg_max(Message, epoch(ce) - epoch(cs)) AS main_reason
  FROM c
  GROUP BY turbine
)
SELECT e.turbine,
       e.stop_events,
       round(u.downtime_hours, 2) AS downtime_hours,
       round(e.longest_stop_hours, 2) AS longest_stop_hours,
       e.main_reason
FROM evs e
JOIN un u USING (turbine)
ORDER BY e.turbine;
