SELECT CASE
         WHEN CurrentGameMode IS NULL OR CurrentGameMode = 'None' THEN 'No level (menu/login)'
         ELSE CurrentGameMode END AS game_mode,
       count(*) AS answers,
       count(DISTINCT pid) AS players,
       round(avg(response), 2) AS mean_score,
       round(median(response), 1) AS median_score
FROM read_parquet('{data}/study_prompt_answered.parquet')
WHERE LastStudyPromptType = 'Wellbeing' AND response IS NOT NULL
GROUP BY 1
ORDER BY answers DESC, game_mode
