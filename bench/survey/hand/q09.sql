SELECT
    WEEK,
    round(
        100.0 * sum(CASE WHEN PRICECHNG = 1 AND PRICECOPE1 = 1 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN PRICECHNG = 1 AND PRICECOPE1 <> -88 THEN PWEIGHT ELSE 0 END), 3
    ) AS lower_price_shop_pct,
    round(
        100.0 * sum(CASE WHEN PRICECHNG = 1 AND PRICECOPE19 = 1 THEN PWEIGHT ELSE 0 END)
        / sum(CASE WHEN PRICECHNG = 1 AND PRICECOPE19 <> -88 THEN PWEIGHT ELSE 0 END), 3
    ) AS no_changes_pct,
    round(
        sum(CASE WHEN PRICECHNG = 1 AND PRICECOPE1 <> -88 THEN PWEIGHT ELSE 0 END) / 1000000.0, 3
    ) AS eligible_adults_millions
FROM read_parquet('{data}/pulse_puf.parquet')
WHERE WEEK = 63
GROUP BY WEEK
ORDER BY WEEK;
