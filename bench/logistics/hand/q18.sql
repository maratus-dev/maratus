-- Disruption days of 2024: system cancel rate above 3 times the median day. How much of the year sits in them?
WITH day AS (
  SELECT FlightDate, count(*) AS scheduled,
         count(*) FILTER (WHERE Cancelled = 1) AS cancelled,
         count(*) FILTER (WHERE CancellationCode = 'B') AS weather_cancelled,
         sum(ArrDelayMinutes) AS late_minutes
  FROM read_parquet('{data}/flights_2024.parquet')
  GROUP BY 1
), flagged AS (
  SELECT *, cancelled / scheduled > 3 * median(cancelled / scheduled) OVER () AS disrupted FROM day
)
SELECT CASE WHEN disrupted THEN 'disruption' ELSE 'normal' END AS day_type,
       count(*) AS days,
       CAST(sum(scheduled) AS BIGINT) AS scheduled,
       CAST(sum(cancelled) AS BIGINT) AS cancelled,
       round(sum(cancelled) / sum(sum(cancelled)) OVER (), 4) AS share_of_cancellations,
       round(sum(weather_cancelled) / sum(cancelled), 4) AS weather_coded_share,
       round(sum(late_minutes) / sum(sum(late_minutes)) OVER (), 4) AS share_of_late_minutes
FROM flagged
GROUP BY disrupted
ORDER BY day_type
