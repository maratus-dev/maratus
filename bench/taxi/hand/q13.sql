WITH t AS (
    SELECT hvfhs_license_num AS license,
           trip_miles,
           trip_time
    FROM read_parquet('{data}/fhvhv_trips.parquet')
    WHERE trip_miles > 0
      AND trip_miles <= 100
      AND trip_time > 0
      AND trip_time <= 21600
)
SELECT license,
       CASE license
           WHEN 'HV0003' THEN 'Uber'
           WHEN 'HV0005' THEN 'Lyft'
           ELSE license
       END AS platform,
       count(*) AS valid_trips,
       round(sum(trip_miles), 1) AS total_miles,
       round(sum(trip_time) / 3600.0, 1) AS total_hours,
       round(sum(trip_miles) / (sum(trip_time) / 3600.0), 2) AS avg_speed_mph
FROM t
GROUP BY 1, 2
ORDER BY 1
