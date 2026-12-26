SELECT hvfhs_license_num AS license,
       CASE hvfhs_license_num
           WHEN 'HV0003' THEN 'Uber'
           WHEN 'HV0005' THEN 'Lyft'
           ELSE hvfhs_license_num
       END AS platform,
       round(sum(driver_pay), 2) AS driver_pay,
       round(sum(base_passenger_fare + tolls + bcf + sales_tax + congestion_surcharge
                 + airport_fee + tips + cbd_congestion_fee), 2) AS gross_rider_charges,
       round(100.0 * sum(driver_pay)
             / sum(base_passenger_fare + tolls + bcf + sales_tax + congestion_surcharge
                   + airport_fee + tips + cbd_congestion_fee), 2) AS driver_share_of_gross_pct,
       round(100.0 * sum(driver_pay) / sum(base_passenger_fare), 2) AS driver_share_of_base_fare_pct
FROM read_parquet('{data}/fhvhv_trips.parquet')
GROUP BY 1, 2
ORDER BY 1
