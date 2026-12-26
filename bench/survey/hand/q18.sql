WITH j AS (
    SELECT
        p.WEEK,
        CAST(p.HWEIGHT AS DOUBLE) AS w0,
        CAST(CASE WHEN p.TSPNDFOOD BETWEEN 0 AND 900 THEN p.TSPNDFOOD ELSE 0 END AS DOUBLE) AS y,
        CAST(CASE WHEN p.TSPNDFOOD BETWEEN 0 AND 900 THEN 1 ELSE 0 END AS DOUBLE) AS valid,
        r.* EXCLUDE (SCRAM, WEEK)
    FROM read_parquet('{data}/pulse_puf.parquet') p
    JOIN read_parquet('{data}/pulse_repwgt.parquet') r
      USING (SCRAM, WEEK)
    WHERE p.WEEK = 63
),
long AS (
    UNPIVOT j ON COLUMNS('^HWEIGHT[0-9]+$')
    INTO NAME rep_name VALUE w
),
est AS (
    SELECT
        sum(w0 * y) AS total,
        sum(w0 * y) / sum(w0 * valid) AS mean,
        sum(w0 * valid) AS valid_weight
    FROM j
),
rep AS (
    SELECT
        sum(w * y) AS total,
        sum(w * y) / sum(w * valid) AS mean
    FROM long
    GROUP BY rep_name
),
stats AS (
    SELECT
        est.total,
        est.mean,
        est.valid_weight,
        sqrt(sum((rep.total - est.total) * (rep.total - est.total)) / (80.0 * 0.25)) AS se_total,
        sqrt(sum((rep.mean - est.mean) * (rep.mean - est.mean)) / (80.0 * 0.25)) AS se_mean
    FROM est CROSS JOIN rep
    GROUP BY est.total, est.mean, est.valid_weight
)
SELECT
    63 AS week,
    round(total / 1000000.0, 2) AS total_weekly_spend_millions_usd,
    round(se_total / 1000000.0, 2) AS se_total_millions_usd,
    round(CAST(1.6448536269514722 AS DOUBLE) * se_total / 1000000.0, 2) AS moe90_total_millions_usd,
    round(mean, 2) AS mean_weekly_spend_per_reporting_household_usd,
    round(se_mean, 2) AS se_mean_usd,
    round(CAST(1.6448536269514722 AS DOUBLE) * se_mean, 2) AS moe90_mean_usd,
    round(valid_weight / 1000000.0, 2) AS reporting_households_millions
FROM stats;
