-- Summer 2024 (Jun-Aug): reported arrival delay minutes by cause at the 10 busiest destinations.
WITH f AS (
  SELECT Dest, CarrierDelay, WeatherDelay, NASDelay, SecurityDelay, LateAircraftDelay
  FROM read_parquet('{data}/flights_2024.parquet')
  WHERE Month IN (6, 7, 8)
), top AS (
  SELECT Dest FROM f GROUP BY 1 ORDER BY count(*) DESC, Dest LIMIT 10
), m AS (
  SELECT Dest, sum(CarrierDelay) AS c, sum(WeatherDelay) AS w, sum(NASDelay) AS n, sum(SecurityDelay) AS s, sum(LateAircraftDelay) AS l
  FROM f SEMI JOIN top USING (Dest)
  GROUP BY 1
)
SELECT Dest AS dest,
       CAST(c + w + n + s + l AS BIGINT) AS delay_minutes,
       round(c / (c + w + n + s + l), 4) AS carrier_share,
       round(w / (c + w + n + s + l), 4) AS extreme_weather_share,
       round(n / (c + w + n + s + l), 4) AS nas_share,
       round(s / (c + w + n + s + l), 4) AS security_share,
       round(l / (c + w + n + s + l), 4) AS late_aircraft_share
FROM m
ORDER BY delay_minutes DESC, dest
