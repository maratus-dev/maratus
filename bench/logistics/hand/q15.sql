-- July 2024 turnarounds: the same aircraft, same day, arrives and next departs from that airport.
WITH legs AS (
  SELECT Operating_Airline AS carrier, Tail_Number, FlightDate, Origin, Dest, CRSDepTime, Cancelled, Diverted, Marketing_Airline_Network, Flight_Number_Marketing_Airline,
         CAST(substr(CRSDepTime, 1, 2) AS INT) * 60 + CAST(substr(CRSDepTime, 3, 2) AS INT) AS dep_min,
         CAST(substr(CRSArrTime, 1, 2) AS INT) * 60 + CAST(substr(CRSArrTime, 3, 2) AS INT) AS arr_min,
         DepDelay, ArrDelay
  FROM read_parquet('{data}/flights_2024.parquet')
  WHERE Month = 7 AND Cancelled = 0 AND Tail_Number IS NOT NULL AND Tail_Number <> ''
), chain AS (
  SELECT *,
         lag(Dest) OVER w AS prev_dest, lag(arr_min) OVER w AS prev_arr_min, lag(ArrDelay) OVER w AS prev_arr_delay,
         lag(Diverted) OVER w AS prev_diverted
  FROM legs
  WINDOW w AS (PARTITION BY Tail_Number, FlightDate ORDER BY CRSDepTime, Origin, Dest, Marketing_Airline_Network, Flight_Number_Marketing_Airline)
), turns AS (
  SELECT carrier, dep_min - prev_arr_min AS sched_ground, dep_min + DepDelay - (prev_arr_min + prev_arr_delay) AS actual_ground, DepDelay AS dep_delay
  FROM chain
  WHERE prev_dest = Origin AND prev_diverted = 0 AND prev_arr_delay IS NOT NULL AND DepDelay IS NOT NULL
    AND dep_min - prev_arr_min BETWEEN 0 AND 360
)
SELECT carrier AS operating_carrier,
       count(*) AS turns,
       median(sched_ground) AS median_scheduled_ground_min,
       median(actual_ground) AS median_actual_ground_min,
       round(count(*) FILTER (WHERE dep_delay > 0 AND actual_ground > sched_ground) / count(*), 4) AS delay_added_rate
FROM turns
GROUP BY 1
ORDER BY turns DESC, operating_carrier
