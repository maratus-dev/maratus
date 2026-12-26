SELECT count(*) AS all_trips,
       count(*) FILTER (WHERE wav_request_flag = 'Y') AS wav_requests,
       count(*) FILTER (WHERE wav_request_flag = 'Y' AND wav_match_flag = 'Y') AS wav_requests_matched,
       round(100.0 * count(*) FILTER (WHERE wav_request_flag = 'Y' AND wav_match_flag = 'Y')
             / NULLIF(count(*) FILTER (WHERE wav_request_flag = 'Y'), 0), 2) AS request_match_rate_pct,
       count(*) FILTER (WHERE wav_match_flag = 'Y') AS wav_match_flag_y_trips,
       round(100.0 * count(*) FILTER (WHERE wav_request_flag = 'Y') / count(*), 3) AS request_share_pct
FROM read_parquet('{data}/fhvhv_trips.parquet')
