SELECT LastStudyPromptType AS prompt_type,
       count(response) AS answers,
       count(DISTINCT pid) AS players,
       round(avg(response), 2) AS mean_score,
       round(median(response), 1) AS median_score,
       round(count(*) FILTER (WHERE response = 1000) * 1.0 / count(response), 4) AS share_at_1000,
       round(count(*) FILTER (WHERE response < 300) * 1.0 / count(response), 4) AS share_below_300
FROM read_parquet('{data}/study_prompt_answered.parquet')
GROUP BY 1
ORDER BY mean_score DESC, prompt_type
