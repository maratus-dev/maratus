SELECT turbine,
       round(sum("Energy Export (kWh)") / sum("Energy Theoretical (kWh)"), 4) AS weighted_ratio,
       round(avg("Production Factor"), 4) AS simple_mean_production_factor,
       round(avg("Performance Index"), 4) AS simple_mean_performance_index,
       round(100 * (avg("Production Factor") /
             (sum("Energy Export (kWh)") / sum("Energy Theoretical (kWh)")) - 1), 1) AS pf_overstatement_pct
FROM read_parquet('{data}/turbine_data.parquet')
WHERE "# Date and time" >= TIMESTAMP '2022-03-14 00:00:00'
  AND "# Date and time" <  TIMESTAMP '2022-03-21 00:00:00'
GROUP BY turbine
ORDER BY turbine;
