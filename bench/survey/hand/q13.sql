SELECT
    WEEK,
    round(
        100.0 * sum(CASE WHEN PRIVHLTH = 1 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN PRIVHLTH IN (1, 2) THEN PWEIGHT ELSE 0 END), 3
    ) AS private_insurance_pct,
    round(
        100.0 * sum(CASE WHEN PUBHLTH = 1 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN PUBHLTH IN (1, 2) THEN PWEIGHT ELSE 0 END), 3
    ) AS public_insurance_pct,
    round(
        100.0 * sum(CASE WHEN PRIVHLTH = 3 THEN PWEIGHT ELSE 0 END) / sum(PWEIGHT), 3
    ) AS private_recoded_missing_pct,
    round(
        100.0 * sum(CASE WHEN PUBHLTH = 3 THEN PWEIGHT ELSE 0 END) / sum(PWEIGHT), 3
    ) AS public_recoded_missing_pct
FROM read_parquet('{data}/pulse_puf.parquet')
WHERE WEEK = 63
GROUP BY WEEK
ORDER BY WEEK;
