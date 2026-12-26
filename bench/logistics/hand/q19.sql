-- July 2024 aircraft utilisation: block hours per aircraft per day it flew, by operating carrier.
WITH ad AS (
  SELECT Operating_Airline AS carrier, Tail_Number, FlightDate, sum(ActualElapsedTime) AS block_min, count(*) AS legs
  FROM read_parquet('{data}/flights_2024.parquet')
  WHERE Month = 7 AND Cancelled = 0 AND Diverted = 0 AND Tail_Number IS NOT NULL AND Tail_Number <> ''
  GROUP BY ALL
)
SELECT carrier AS operating_carrier,
       count(DISTINCT Tail_Number) AS aircraft,
       count(*) AS aircraft_days,
       round(sum(block_min) / 60.0 / count(*), 2) AS block_hours_per_aircraft_day,
       round(sum(legs) / count(*), 2) AS legs_per_aircraft_day
FROM ad
GROUP BY 1
ORDER BY block_hours_per_aircraft_day DESC, operating_carrier
