-- Who flies for whom: 2024 scorecard of each operating carrier inside each marketing network.
SELECT Marketing_Airline_Network AS network,
       Operating_Airline AS operating_carrier,
       count(*) AS scheduled,
       round(count(*) / sum(count(*)) OVER (PARTITION BY Marketing_Airline_Network), 4) AS share_of_network,
       round(count(*) FILTER (WHERE ArrDel15 = 0) / count(*), 4) AS ontime_rate,
       round(count(*) FILTER (WHERE Cancelled = 1) / count(*), 4) AS cancel_rate
FROM read_parquet('{data}/flights_2024.parquet')
GROUP BY 1, 2
ORDER BY network, scheduled DESC, operating_carrier
