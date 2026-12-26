-- June 2024 taxi-out at the 10 busiest origins; excess over the airport's own unimpeded time (its 10th percentile).
WITH f AS (
  SELECT Origin, TaxiOut FROM read_parquet('{data}/flights_2024.parquet') WHERE Month = 6 AND Cancelled = 0 AND TaxiOut IS NOT NULL
), a AS (
  SELECT Origin, count(*) AS departures, avg(TaxiOut) AS avg_taxi, quantile_cont(TaxiOut, 0.9) AS p90,
         quantile_cont(TaxiOut, 0.1) AS unimpeded
  FROM f GROUP BY 1 ORDER BY departures DESC, Origin LIMIT 10
)
SELECT a.Origin AS origin, a.departures,
       round(a.avg_taxi, 2) AS avg_taxi_out_min,
       round(a.p90, 1) AS p90_taxi_out_min,
       round(a.unimpeded, 1) AS unimpeded_min,
       round(sum(greatest(f.TaxiOut - a.unimpeded, 0)) / 60.0, 0) AS excess_hours
FROM a JOIN f USING (Origin)
GROUP BY ALL
ORDER BY avg_taxi_out_min DESC, origin
