-- 2024 league table of marketing networks, DOT consumer report convention.
SELECT Marketing_Airline_Network AS network,
       count(*) AS scheduled,
       round(count(*) FILTER (WHERE ArrDel15 = 0) / count(*), 4) AS ontime_rate,
       round(count(*) FILTER (WHERE ArrDel15 = 1) / count(*), 4) AS late_rate,
       round(count(*) FILTER (WHERE Cancelled = 1) / count(*), 4) AS cancel_rate,
       round(count(*) FILTER (WHERE Diverted = 1) / count(*), 4) AS divert_rate
FROM read_parquet('{data}/flights_2024.parquet')
GROUP BY 1
ORDER BY ontime_rate DESC, network
