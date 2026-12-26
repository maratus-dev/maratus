WITH answered AS (
    -- adults who answered all six items: the same rows above and below the division
    SELECT
        WEEK,
        PWEIGHT,
        greatest(SEEING, HEARING, REMEMBERING, MOBILITY, SELFCARE, UNDERSTAND) AS worst
    FROM read_parquet('{data}/pulse_puf.parquet')
    WHERE WEEK = 63
      AND SEEING BETWEEN 1 AND 4
      AND HEARING BETWEEN 1 AND 4
      AND REMEMBERING BETWEEN 1 AND 4
      AND MOBILITY BETWEEN 1 AND 4
      AND SELFCARE BETWEEN 1 AND 4
      AND UNDERSTAND BETWEEN 1 AND 4
)
SELECT
    WEEK,
    round(100.0 * sum(CASE WHEN worst >= 3 THEN PWEIGHT ELSE 0 END) / sum(PWEIGHT), 3) AS disability_pct
FROM answered
GROUP BY WEEK
ORDER BY WEEK;
