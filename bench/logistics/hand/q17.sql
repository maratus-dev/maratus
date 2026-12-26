-- Delta connections at ATL, July 2024: inbound scheduled to arrive 40 to 180 minutes before an outbound leaves (other than back
-- where it came from). Broken = either leg cancelled or diverted, or less than 30 actual minutes between them.
WITH f AS (
  SELECT DayofMonth AS d, Origin, Dest, Cancelled, Diverted, DepDelay, ArrDelay,
         CAST(substr(CRSDepTime, 1, 2) AS INT) * 60 + CAST(substr(CRSDepTime, 3, 2) AS INT) AS dep_min,
         CAST(substr(CRSArrTime, 1, 2) AS INT) * 60 + CAST(substr(CRSArrTime, 3, 2) AS INT) AS arr_min,
         CAST(CRSElapsedTime AS INT) AS elapsed
  FROM read_parquet('{data}/flights_2024.parquet')
  WHERE Month = 7 AND Marketing_Airline_Network = 'DL' AND (Origin = 'ATL' OR Dest = 'ATL')
), inbound AS (
  SELECT d, Origin AS from_airport, Cancelled, Diverted, ArrDelay,
         dep_min + elapsed + (((arr_min - dep_min - elapsed + 720) % 1440 + 1440) % 1440 - 720) AS sta
  FROM f WHERE Dest = 'ATL'
), pairs AS (
  SELECT i.d, (i.Cancelled = 1 OR i.Diverted = 1 OR o.Cancelled = 1) AS lost_leg,
         (o.dep_min + o.DepDelay) - (i.sta + i.ArrDelay) AS actual_gap
  FROM inbound AS i
  JOIN f AS o ON o.Origin = 'ATL' AND o.d = i.d AND o.Dest <> i.from_airport AND o.dep_min - i.sta BETWEEN 40 AND 180
  WHERE i.sta < 1440
)
SELECT CASE WHEN d BETWEEN 19 AND 24 THEN 'outage 19-24 Jul' ELSE 'rest of July' END AS period,
       count(*) AS scheduled_connections,
       count(*) FILTER (WHERE lost_leg) AS lost_leg,
       count(*) FILTER (WHERE NOT lost_leg AND actual_gap < 30) AS too_tight,
       round(count(*) FILTER (WHERE lost_leg OR actual_gap < 30) / count(*), 4) AS broken_rate
FROM pairs
GROUP BY 1
ORDER BY 1
