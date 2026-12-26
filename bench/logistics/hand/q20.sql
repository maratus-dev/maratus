-- The IT outage of 19 July 2024: per network, when was the daily cancel rate back to normal?
-- Normal = not above twice the network's median daily rate of 1-18 July (and not above 2 percent).
WITH day AS (
  SELECT Marketing_Airline_Network AS network, FlightDate,
         count(*) FILTER (WHERE Cancelled = 1) / count(*) AS rate,
         count(*) FILTER (WHERE Cancelled = 1) AS cancelled
  FROM read_parquet('{data}/flights_2024.parquet')
  WHERE Month = 7
  GROUP BY 1, 2
), base AS (
  SELECT network, greatest(2 * median(rate), 0.02) AS threshold FROM day WHERE FlightDate < DATE '2024-07-19' GROUP BY 1
), back AS (
  SELECT network, min(FlightDate) AS first_normal_day
  FROM day JOIN base USING (network)
  WHERE FlightDate >= DATE '2024-07-19' AND rate <= threshold
  GROUP BY 1
)
SELECT d.network,
       CAST(sum(d.cancelled) FILTER (WHERE d.FlightDate >= DATE '2024-07-19' AND d.FlightDate < b.first_normal_day) AS BIGINT) AS cancelled_until_normal,
       round(max(d.rate) FILTER (WHERE d.FlightDate BETWEEN DATE '2024-07-19' AND DATE '2024-07-25'), 4) AS worst_day_rate,
       round(any_value(base.threshold), 4) AS threshold,
       b.first_normal_day,
       date_diff('day', DATE '2024-07-19', b.first_normal_day) AS days_to_normal
FROM day AS d JOIN back AS b USING (network) JOIN base USING (network)
GROUP BY d.network, b.first_normal_day
ORDER BY cancelled_until_normal DESC NULLS LAST, d.network
