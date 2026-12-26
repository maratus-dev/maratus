SELECT
    round(
        100.0 * sum(CASE WHEN CURFOODSUF IN (3, 4) THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN CURFOODSUF BETWEEN 1 AND 4 THEN PWEIGHT ELSE 0 END), 3
    ) AS food_insufficient_pct,
    round(
        sum(CASE WHEN CURFOODSUF IN (3, 4) THEN PWEIGHT ELSE 0 END) / 1000000.0, 3
    ) AS insufficient_adult_weeks_millions,
    round(
        sum(CASE WHEN CURFOODSUF BETWEEN 1 AND 4 THEN PWEIGHT ELSE 0 END) / 1000000.0, 3
    ) AS valid_adult_weeks_millions
FROM read_parquet('{data}/pulse_puf.parquet');
