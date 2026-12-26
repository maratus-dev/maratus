SELECT hvfhs_license_num AS license,
       CASE hvfhs_license_num
           WHEN 'HV0003' THEN 'Uber'
           WHEN 'HV0005' THEN 'Lyft'
           ELSE hvfhs_license_num
       END AS platform,
       count(*) FILTER (WHERE shared_request_flag = 'Y') AS shared_requests,
       count(*) FILTER (WHERE shared_request_flag = 'Y' AND shared_match_flag = 'Y') AS shared_matched,
       round(100.0 * count(*) FILTER (WHERE shared_request_flag = 'Y' AND shared_match_flag = 'Y')
             / NULLIF(count(*) FILTER (WHERE shared_request_flag = 'Y'), 0), 2) AS match_rate_pct
FROM read_parquet('{data}/fhvhv_trips.parquet')
GROUP BY 1, 2
ORDER BY 1
