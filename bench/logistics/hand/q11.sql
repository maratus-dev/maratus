-- Chronically delayed flights (14 CFR 399.81) in 2024: 10+ scheduled operations in a month, more than half of them
-- cancelled or arriving more than 30 minutes late. Then: how many stayed chronic more than 4 months running.
WITH fm AS (
  SELECT Marketing_Airline_Network AS network, Flight_Number_Marketing_Airline AS flight, Origin, Dest, Month,
         count(*) AS ops,
         count(*) FILTER (WHERE Cancelled = 1 OR ArrDelay > 30) AS bad
  FROM read_parquet('{data}/flights_2024.parquet')
  GROUP BY ALL
), chronic AS (
  SELECT *, Month - row_number() OVER (PARTITION BY network, flight, Origin, Dest ORDER BY Month) AS run
  FROM fm
  WHERE ops >= 10 AND bad > ops / 2.0
), runs AS (
  SELECT network, flight, Origin, Dest, run, count(*) AS months FROM chronic GROUP BY ALL
)
SELECT network,
       CAST(sum(months) AS BIGINT) AS chronic_flight_months,
       count(DISTINCT (flight, Origin, Dest)) AS chronic_flights,
       count(*) FILTER (WHERE months > 4) AS runs_over_4_months
FROM runs
GROUP BY 1
ORDER BY chronic_flight_months DESC, network
