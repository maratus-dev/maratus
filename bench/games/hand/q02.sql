SELECT CAST(Time_utc AS DATE) AS day,
       count(response) AS answers,
       count(DISTINCT pid) AS players,
       round(avg(response), 2) AS mean_score,
       round(sum(CASE WHEN response < 500 THEN 1 ELSE 0 END) * 1.0 / count(response), 4) AS share_below_500
FROM read_parquet('{data}/study_prompt_answered.parquet')
WHERE LastStudyPromptType = 'Wellbeing'
  AND response IS NOT NULL
  AND Time_utc >= TIMESTAMP '2023-03-15' AND Time_utc < TIMESTAMP '2023-03-29'
GROUP BY 1
ORDER BY 1
