WITH ev AS (
  SELECT DISTINCT turbine, "Timestamp start" AS s, "Timestamp end" AS e
  FROM read_parquet('{data}/status.parquet')
  WHERE Status = 'Stop' AND "Timestamp end" IS NOT NULL
    AND "Timestamp start" < TIMESTAMP '2023-01-01 00:00:00'
    AND "Timestamp end"   > TIMESTAMP '2022-01-01 00:00:00'
),
c AS (
  SELECT turbine,
         greatest(s, TIMESTAMP '2022-01-01 00:00:00') AS cs,
         least(e, TIMESTAMP '2023-01-01 00:00:00') AS ce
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
  SELECT turbine, sum(epoch(me) - epoch(ms)) / 3600.0 AS stop_hours
  FROM m
  GROUP BY turbine
),
evs AS (
  SELECT turbine, count(*) AS stop_events FROM c GROUP BY turbine
),
a AS (
  SELECT turbine,
         avg("Time-based System Avail.") AS sysa,
         avg("Time-based Contractual Avail.") AS cona,
         avg("Data Availability") AS da
  FROM read_parquet('{data}/turbine_data.parquet')
  WHERE "# Date and time" >= TIMESTAMP '2022-01-01 00:00:00'
    AND "# Date and time" <  TIMESTAMP '2023-01-01 00:00:00'
  GROUP BY turbine
)
SELECT u.turbine,
       e.stop_events,
       round(u.stop_hours, 2) AS stop_hours_union,
       round(1 - u.stop_hours / 8760.0, 4) AS derived_time_availability,
       round(a.sysa, 4) AS scada_time_system_availability,
       round(a.cona, 4) AS scada_time_contractual_availability,
       round(a.da, 4) AS scada_data_availability
FROM un u
JOIN evs e USING (turbine)
JOIN a USING (turbine)
ORDER BY u.turbine;
