-- First departure from 04:00 local of each aircraft on 2024-07-16, at five large hubs: did the day start on time?
WITH legs AS (
  SELECT Tail_Number, Origin, DepDelay,
         row_number() OVER (PARTITION BY Tail_Number ORDER BY CRSDepTime, OriginAirportID) AS leg
  FROM read_parquet('{data}/flights_2024.parquet')
  WHERE FlightDate = DATE '2024-07-16' AND Cancelled = 0 AND Tail_Number IS NOT NULL AND Tail_Number <> '' AND CRSDepTime >= '0400'
)
SELECT Origin AS origin,
       count(*) AS first_departures,
       count(*) FILTER (WHERE DepDelay <= 0) AS on_schedule,
       round(count(*) FILTER (WHERE DepDelay <= 0) / count(DepDelay), 4) AS d0_rate,
       round(avg(greatest(DepDelay, 0)), 1) AS avg_delay_min
FROM legs
WHERE leg = 1 AND Origin IN ('ATL', 'CLT', 'DEN', 'DFW', 'ORD')
GROUP BY 1
ORDER BY 1
