WITH cur AS (
  SELECT turbine,
         sum(epoch(least("Timestamp end", TIMESTAMP '2023-01-01 00:00:00')) -
             epoch(greatest("Timestamp start", TIMESTAMP '2022-01-01 00:00:00'))) / 3600.0 AS curt_h
  FROM (
    SELECT DISTINCT turbine, "Timestamp start", "Timestamp end"
    FROM read_parquet('{data}/status.parquet')
    WHERE Status = 'Curtailment'
      AND "Timestamp start" < TIMESTAMP '2023-01-01 00:00:00'
      AND "Timestamp end"   > TIMESTAMP '2022-01-01 00:00:00'
  )
  GROUP BY turbine
),
d AS (
  SELECT turbine,
         sum("Lost Production to Curtailment (Total) (kWh)") AS lost,
         sum("Energy Export (kWh)") AS e,
         sum("Energy Theoretical (kWh)") AS th
  FROM read_parquet('{data}/turbine_data.parquet')
  WHERE "# Date and time" >= TIMESTAMP '2022-01-01 00:00:00'
    AND "# Date and time" <  TIMESTAMP '2023-01-01 00:00:00'
  GROUP BY turbine
),
all_per AS (
  SELECT d.turbine, cur.curt_h, d.lost, d.e, d.th
  FROM d JOIN cur USING (turbine)
),
out AS (
  SELECT turbine, round(curt_h, 2) AS curtailed_turbine_hours,
         round(lost, 1) AS lost_curtailment_kwh,
         round(e, 1) AS export_kwh,
         round(th, 1) AS theoretical_kwh,
         round(100 * lost / nullif(th, 0), 3) AS lost_pct_of_theoretical
  FROM all_per
  UNION ALL
  SELECT 'Kelmarsh farm' AS turbine,
         round(sum(curt_h), 2) AS curtailed_turbine_hours,
         round(sum(lost), 1) AS lost_curtailment_kwh,
         round(sum(e), 1) AS export_kwh,
         round(sum(th), 1) AS theoretical_kwh,
         round(100 * sum(lost) / nullif(sum(th), 0), 3) AS lost_pct_of_theoretical
  FROM all_per
)
SELECT * FROM out ORDER BY turbine;
