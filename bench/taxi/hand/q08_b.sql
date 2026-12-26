WITH base AS (
    SELECT hvfhs_license_num AS license,
           sum(CASE WHEN shared_request_flag = 'Y' THEN 1 ELSE 0 END) AS shared_requests,
           sum(CASE WHEN shared_request_flag = 'Y' AND shared_match_flag = 'Y' THEN 1 ELSE 0 END) AS shared_matched
    FROM read_parquet('{data}/fhvhv_trips.parquet')
    GROUP BY 1
)
SELECT license,
       CASE license
           WHEN 'HV0003' THEN 'Uber'
           WHEN 'HV0005' THEN 'Lyft'
           ELSE license
       END AS platform,
       shared_requests,
       shared_matched,
       round(100.0 * shared_matched / NULLIF(shared_requests, 0), 2) AS match_rate_pct
FROM base
ORDER BY license
