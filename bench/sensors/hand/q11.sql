WITH stop AS (
  SELECT DISTINCT turbine, "Timestamp start" AS s, "Timestamp end" AS e, Message
  FROM read_parquet('{data}/status.parquet')
  WHERE Status = 'Stop' AND "Timestamp end" IS NOT NULL
    AND "Timestamp start" < TIMESTAMP '2022-12-19 00:00:00'
    AND "Timestamp end"   > TIMESTAMP '2022-12-12 00:00:00'
),
ic AS (
  SELECT turbine,
         count(*) FILTER (WHERE Message ILIKE '%Icing%') AS icing_events,
         sum(CASE WHEN Message ILIKE '%Icing%'
                  THEN epoch(least(e, TIMESTAMP '2022-12-19 00:00:00')) -
                       epoch(greatest(s, TIMESTAMP '2022-12-12 00:00:00'))
                  ELSE 0 END) / 3600.0 AS icing_h
  FROM stop
  GROUP BY turbine
),
d AS (
  SELECT turbine,
         sum("Energy Export (kWh)") AS e,
         sum("Energy Budget - Default (kWh)") AS b,
         sum("Lost Production to Downtime (kWh)") AS lpd
  FROM read_parquet('{data}/turbine_data.parquet')
  WHERE "# Date and time" >= TIMESTAMP '2022-12-12 00:00:00'
    AND "# Date and time" <  TIMESTAMP '2022-12-19 00:00:00'
  GROUP BY turbine
)
SELECT d.turbine,
       ic.icing_events,
       round(ic.icing_h, 2) AS icing_hours,
       round(d.e, 1) AS export_kwh,
       round(d.b, 1) AS budget_kwh,
       round(100 * (d.e / d.b - 1), 2) AS variance_pct,
       round(d.lpd, 1) AS lost_downtime_kwh
FROM d JOIN ic USING (turbine)
ORDER BY d.turbine;
