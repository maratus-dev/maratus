WITH per AS (
  SELECT turbine,
         sum("Energy Export (kWh)") AS actual,
         sum("Energy Theoretical (kWh)") AS theoretical,
         sum("Lost Production to Downtime (kWh)") AS lost_downtime,
         sum("Lost Production to Performance (kWh)") AS lost_performance,
         sum("Lost Production to Curtailment (Total) (kWh)") AS lost_curtailment,
         sum("Lost Production Total (kWh)") AS lost_total
  FROM read_parquet('{data}/turbine_data.parquet')
  WHERE "# Date and time" >= TIMESTAMP '2022-03-14 00:00:00'
    AND "# Date and time" <  TIMESTAMP '2022-03-21 00:00:00'
  GROUP BY turbine
),
farm AS (
  SELECT 'Kelmarsh farm' AS turbine,
         sum(actual) AS actual,
         sum(theoretical) AS theoretical,
         sum(lost_downtime) AS lost_downtime,
         sum(lost_performance) AS lost_performance,
         sum(lost_curtailment) AS lost_curtailment,
         sum(lost_total) AS lost_total
  FROM per
),
all_rows AS (
  SELECT * FROM per UNION ALL SELECT * FROM farm
)
SELECT turbine,
       round(actual, 1) AS actual_kwh,
       round(theoretical, 1) AS theoretical_kwh,
       round(lost_downtime, 1) AS lost_downtime_kwh,
       round(lost_performance, 1) AS lost_performance_kwh,
       round(lost_curtailment, 1) AS lost_curtailment_kwh,
       round(lost_total, 1) AS lost_total_kwh,
       round(actual + lost_total - theoretical, 2) AS reconciliation_gap_kwh
FROM all_rows
ORDER BY turbine;
