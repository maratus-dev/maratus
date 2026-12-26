-- Q3 2024: how delay builds along an aircraft's day. Leg number = order of the flown legs of a tail on a date.
WITH legs AS (
  SELECT Tail_Number, FlightDate, Origin, Dest, DepDel15, ArrDel15, CRSDepTime, Marketing_Airline_Network, Flight_Number_Marketing_Airline
  FROM read_parquet('{data}/flights_2024.parquet')
  WHERE Quarter = 3 AND Cancelled = 0 AND Tail_Number IS NOT NULL AND Tail_Number <> ''
), chain AS (
  SELECT *,
         row_number() OVER w AS leg, lag(Dest) OVER w AS prev_dest, lag(ArrDel15) OVER w AS prev_late
  FROM legs
  WINDOW w AS (PARTITION BY Tail_Number, FlightDate ORDER BY CRSDepTime, Origin, Dest, Marketing_Airline_Network, Flight_Number_Marketing_Airline)
)
SELECT least(leg, 7) AS leg_of_day,
       count(*) AS departures,
       round(count(*) FILTER (WHERE DepDel15 = 1) / count(DepDel15), 4) AS late15_rate,
       count(*) FILTER (WHERE DepDel15 = 1 AND prev_dest = Origin AND prev_late IS NOT NULL) AS late_with_known_inbound,
       round(count(*) FILTER (WHERE DepDel15 = 1 AND prev_dest = Origin AND prev_late = 1)
             / nullif(count(*) FILTER (WHERE DepDel15 = 1 AND prev_dest = Origin AND prev_late IS NOT NULL), 0), 4) AS share_inbound_also_late
FROM chain
GROUP BY 1
ORDER BY 1
