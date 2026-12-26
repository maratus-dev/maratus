SELECT hvfhs_license_num AS license,
       CASE hvfhs_license_num
           WHEN 'HV0003' THEN 'Uber'
           WHEN 'HV0005' THEN 'Lyft'
           ELSE hvfhs_license_num
       END AS platform,
       count(*) AS trips,
       round(avg(base_passenger_fare), 2) AS avg_base_passenger_fare,
       round(avg(tips), 2) AS avg_tip,
       round(avg(driver_pay), 2) AS avg_driver_pay,
       round(avg(tips) FILTER (WHERE tips > 0), 2) AS avg_tip_when_tipped
FROM read_parquet('{data}/fhvhv_trips.parquet')
WHERE pickup_datetime >= TIMESTAMP '2026-03-01 00:00:00'
  AND pickup_datetime < TIMESTAMP '2026-04-01 00:00:00'
GROUP BY 1, 2
ORDER BY 1
