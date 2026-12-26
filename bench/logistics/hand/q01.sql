-- Yesterday (2024-07-16) by marketing network: schedule, completion, A14 on-time (cancelled and diverted count as late), D0.
SELECT Marketing_Airline_Network AS network,
       count(*) AS scheduled,
       count(*) FILTER (WHERE Cancelled = 1) AS cancelled,
       count(*) FILTER (WHERE Diverted = 1) AS diverted,
       round(1.0 - count(*) FILTER (WHERE Cancelled = 1) / count(*), 4) AS completion_factor,
       round(count(*) FILTER (WHERE ArrDel15 = 0) / count(*), 4) AS ontime_arrival_rate,
       round(count(*) FILTER (WHERE Cancelled = 0 AND DepDelay <= 0) / nullif(count(*) FILTER (WHERE Cancelled = 0 AND DepDelay IS NOT NULL), 0), 4) AS d0_rate
FROM read_parquet('{data}/flights_2024.parquet')
WHERE FlightDate = DATE '2024-07-16'
GROUP BY 1
ORDER BY 1
