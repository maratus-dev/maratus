-- 2024 block hours by operating carrier (flown flights only): actual against scheduled.
SELECT Operating_Airline AS operating_carrier,
       count(*) AS flown,
       round(sum(CRSElapsedTime) / 60.0, 0) AS scheduled_block_hours,
       round(sum(ActualElapsedTime) / 60.0, 0) AS actual_block_hours,
       round((sum(ActualElapsedTime) - sum(CRSElapsedTime)) / count(*), 2) AS actual_minus_scheduled_min_per_flight,
       round(count(*) FILTER (WHERE ActualElapsedTime > CRSElapsedTime) / count(*), 4) AS over_schedule_rate
FROM read_parquet('{data}/flights_2024.parquet')
WHERE Cancelled = 0 AND Diverted = 0 AND ActualElapsedTime IS NOT NULL AND CRSElapsedTime IS NOT NULL
GROUP BY 1
ORDER BY actual_block_hours DESC, operating_carrier
