WITH p AS (
  SELECT pid, avg(response) AS prompt_mean
  FROM read_parquet('{data}/study_prompt_answered.parquet')
  WHERE LastStudyPromptType = 'Wellbeing' AND response IS NOT NULL
  GROUP BY 1),
m AS (
  SELECT pid, avg(response) AS menu_mean
  FROM read_parquet('{data}/mood_reported.parquet')
  WHERE response IS NOT NULL
  GROUP BY 1)
SELECT count(*) AS players_both,
       round(avg(m.menu_mean), 2) AS mean_menu,
       round(avg(p.prompt_mean), 2) AS mean_prompt,
       round(avg(m.menu_mean - p.prompt_mean), 2) AS mean_paired_difference,
       round(median(m.menu_mean - p.prompt_mean), 2) AS median_paired_difference
FROM m JOIN p USING (pid)
