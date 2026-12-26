WITH b AS (
    SELECT
        WEEK,
        PWEIGHT,
        CASE
            WHEN ANXIOUS BETWEEN 1 AND 4 AND WORRY BETWEEN 1 AND 4 THEN
                (CASE ANXIOUS WHEN 1 THEN 0 WHEN 2 THEN 1 WHEN 3 THEN 2 WHEN 4 THEN 3 END)
                +
                (CASE WORRY WHEN 1 THEN 0 WHEN 2 THEN 1 WHEN 3 THEN 2 WHEN 4 THEN 3 END)
        END AS gad2
    FROM read_parquet('{data}/pulse_puf.parquet')
)
SELECT
    WEEK,
    round(
        100.0 * sum(CASE WHEN gad2 >= 3 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN gad2 IS NOT NULL THEN PWEIGHT ELSE 0 END), 3
    ) AS anxiety_positive_pct
FROM b
GROUP BY WEEK
ORDER BY WEEK;
