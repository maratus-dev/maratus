-- Flights of 2024-07-16 that owe passengers something: cancelled, arrived 3+ hours late, or arrived after midnight (local) though scheduled before it.
WITH f AS (
  SELECT Marketing_Airline_Network AS network, Cancelled, Diverted, ArrDelay, FlightDate,
         CAST(substr(CRSDepTime, 1, 2) AS INT) * 60 + CAST(substr(CRSDepTime, 3, 2) AS INT) AS dep_min,
         CAST(substr(CRSArrTime, 1, 2) AS INT) * 60 + CAST(substr(CRSArrTime, 3, 2) AS INT) AS arr_min,
         CAST(CRSElapsedTime AS INT) AS elapsed
  FROM read_parquet('{data}/flights_2024.parquet')
  WHERE FlightDate = DATE '2024-07-16'
), g AS (
  -- scheduled arrival in minutes after local midnight of the flight date, at the destination
  SELECT *, dep_min + elapsed + (((arr_min - dep_min - elapsed + 720) % 1440 + 1440) % 1440 - 720) AS sched_arr_min
  FROM f
)
SELECT network,
       count(*) FILTER (WHERE Cancelled = 1) AS cancelled,
       count(*) FILTER (WHERE Diverted = 1) AS diverted,
       count(*) FILTER (WHERE ArrDelay >= 180) AS arrived_3h_late,
       count(*) FILTER (WHERE sched_arr_min < 1440 AND sched_arr_min + ArrDelay >= 1440) AS arrived_after_midnight
FROM g
GROUP BY 1
ORDER BY 1
