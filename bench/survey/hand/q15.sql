SELECT
    WEEK,
    round(
        100.0 * sum(CASE WHEN THHLD_NUMKID > 0 AND SCHLFDHLP_RV1 = 1 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN THHLD_NUMKID > 0 AND SCHLFDHLP_RV1 <> -88 THEN PWEIGHT ELSE 0 END), 3
    ) AS free_school_meals_pct,
    round(
        100.0 * sum(CASE WHEN THHLD_NUMKID > 0 AND SCHLFDHLP_RV1 = 1 THEN 1.0 ELSE 0 END)
        / sum(CASE WHEN THHLD_NUMKID > 0 AND SCHLFDHLP_RV1 <> -88 THEN 1.0 ELSE 0 END), 3
    ) AS free_school_meals_unweighted_pct,
    round(
        sum(CASE WHEN THHLD_NUMKID > 0 AND SCHLFDHLP_RV1 <> -88 THEN PWEIGHT ELSE 0 END) / 1000000.0, 3
    ) AS adults_with_children_valid_millions
FROM read_parquet('{data}/pulse_puf.parquet')
WHERE WEEK = 63
GROUP BY WEEK
ORDER BY WEEK;
