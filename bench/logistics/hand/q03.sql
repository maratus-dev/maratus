-- Cancellations of the week 2024-07-15..21 by operating carrier and cause.
SELECT Operating_Airline AS operating_carrier,
       count(*) AS scheduled,
       count(*) FILTER (WHERE Cancelled = 1) AS cancelled,
       count(*) FILTER (WHERE CancellationCode = 'A') AS carrier_cause,
       count(*) FILTER (WHERE CancellationCode = 'B') AS weather,
       count(*) FILTER (WHERE CancellationCode = 'C') AS national_air_system,
       count(*) FILTER (WHERE CancellationCode = 'D') AS security,
       round(count(*) FILTER (WHERE Cancelled = 1) / count(*), 4) AS cancel_rate
FROM read_parquet('{data}/flights_2024.parquet')
WHERE FlightDate BETWEEN DATE '2024-07-15' AND DATE '2024-07-21'
GROUP BY 1
ORDER BY cancelled DESC, operating_carrier
