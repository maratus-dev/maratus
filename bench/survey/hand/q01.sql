SELECT
    WEEK,
    round(sum(PWEIGHT))::BIGINT AS adults_weighted,
    count(*)::BIGINT AS respondents,
    round(sum(PWEIGHT) / 1000000.0, 3) AS adults_millions
FROM read_parquet('{data}/pulse_puf.parquet')
GROUP BY WEEK
ORDER BY WEEK;
