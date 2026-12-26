SELECT year("# Date and time") AS year,
       round(sum("Energy Export (kWh)"), 0) AS actual_kwh,
       round(sum("Energy Theoretical (kWh)"), 0) AS theoretical_kwh,
       round(sum("Lost Production to Downtime (kWh)"), 0) AS lost_downtime_kwh,
       round(sum("Lost Production to Performance (kWh)"), 0) AS lost_performance_kwh,
       round(sum("Lost Production to Curtailment (Total) (kWh)"), 0) AS lost_curtailment_kwh,
       round(sum("Lost Production Total (kWh)"), 0) AS lost_total_kwh,
       round(sum("Energy Export (kWh)") + sum("Lost Production Total (kWh)") -
             sum("Energy Theoretical (kWh)"), 0) AS reconciliation_gap_kwh,
       round(100 * sum("Lost Production Total (kWh)") / sum("Energy Theoretical (kWh)"), 3) AS net_loss_pct_of_theoretical
FROM read_parquet('{data}/turbine_data.parquet')
GROUP BY 1
ORDER BY 1;
