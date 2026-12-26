SELECT CAST(date_part('hour', Time) AS INTEGER) AS local_hour,
       count(*) AS logins,
       round(count(*) * 1.0 / sum(count(*)) OVER (), 4) AS share
FROM read_parquet('{data}/player_logged_in.parquet')
WHERE Time_utc >= TIMESTAMP '2023-01-30' AND Time_utc < TIMESTAMP '2023-03-27'
GROUP BY 1
ORDER BY 1
