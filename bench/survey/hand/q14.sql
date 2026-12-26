WITH b AS (
    SELECT
        WEEK,
        PWEIGHT,
        ANXIOUS,
        CASE
            WHEN ANXIOUS BETWEEN 1 AND 4 AND WORRY BETWEEN 1 AND 4 THEN
                (CASE ANXIOUS WHEN 1 THEN 0 WHEN 2 THEN 1 WHEN 3 THEN 2 WHEN 4 THEN 3 END)
                +
                (CASE WORRY WHEN 1 THEN 0 WHEN 2 THEN 1 WHEN 3 THEN 2 WHEN 4 THEN 3 END)
        END AS gad2,
        CASE
            WHEN SEEING = -88 OR HEARING = -88 OR REMEMBERING = -88
              OR MOBILITY = -88 OR SELFCARE = -88 OR UNDERSTAND = -88
            THEN 1 ELSE 0
        END AS disability_missing
    FROM read_parquet('{data}/pulse_puf.parquet')
    WHERE WEEK IN (60, 61, 62)
)
SELECT
    WEEK,
    round(
        100.0 * sum(CASE WHEN ANXIOUS = -88 THEN PWEIGHT ELSE 0 END) / sum(PWEIGHT), 3
    ) AS anxious_missing_pct,
    round(
        100.0 * sum(CASE WHEN disability_missing = 1 THEN PWEIGHT ELSE 0 END) / sum(PWEIGHT), 3
    ) AS disability_missing_pct,
    round(
        100.0 * sum(CASE WHEN gad2 >= 3 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN gad2 IS NOT NULL THEN PWEIGHT ELSE 0 END), 3
    ) AS anxiety_valid_pct,
    round(
        100.0 * sum(CASE WHEN gad2 >= 3 THEN PWEIGHT ELSE 0 END) / sum(PWEIGHT), 3
    ) AS anxiety_all_adults_pct
FROM b
GROUP BY WEEK
ORDER BY WEEK;
