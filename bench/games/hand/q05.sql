SELECT CAST(Time_utc AS DATE) AS day,
       count(*) AS events,
       count(response) AS answered,
       count(*) - count(response) AS missing_response,
       round((count(*) - count(response)) * 1.0 / count(*), 4) AS missing_share,
       count(DISTINCT pid) FILTER (WHERE response IS NOT NULL) AS players_answering
FROM read_parquet('{data}/study_prompt_answered.parquet')
WHERE Time_utc >= TIMESTAMP '2023-03-15' AND Time_utc < TIMESTAMP '2023-03-29'
GROUP BY 1
ORDER BY 1
