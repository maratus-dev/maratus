SELECT
    WEEK,
    round(
        100.0 * sum(CASE WHEN LONGCOVID = 1 THEN PWEIGHT ELSE 0 END) / sum(PWEIGHT), 3
    ) AS long_covid_all_adults_pct,
    round(
        100.0 * sum(CASE WHEN HADCOVIDRV = 1 AND LONGCOVID = 1 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN HADCOVIDRV = 1 AND LONGCOVID IN (1, 2) THEN PWEIGHT ELSE 0 END), 3
    ) AS long_covid_among_infected_valid_pct,
    round(
        sum(CASE WHEN HADCOVIDRV = 1 AND LONGCOVID = 1 THEN PWEIGHT ELSE 0 END) / 1000000.0, 2
    ) AS long_covid_adults_millions,
    round(
        sum(CASE WHEN HADCOVIDRV = 1 AND LONGCOVID IN (1, 2) THEN PWEIGHT ELSE 0 END) / 1000000.0, 2
    ) AS infected_valid_adults_millions
FROM read_parquet('{data}/pulse_puf.parquet')
WHERE WEEK = 63
GROUP BY WEEK
ORDER BY WEEK;
