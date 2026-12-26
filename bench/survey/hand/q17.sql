WITH j AS (
    SELECT
        p.WEEK,
        CAST(p.PWEIGHT AS DOUBLE) AS w0,
        CAST(CASE WHEN p.CURFOODSUF IN (3, 4) THEN 1 ELSE 0 END AS DOUBLE) AS num,
        CAST(CASE WHEN p.CURFOODSUF BETWEEN 1 AND 4 THEN 1 ELSE 0 END AS DOUBLE) AS den,
        r.* EXCLUDE (SCRAM, WEEK)
    FROM read_parquet('{data}/pulse_puf.parquet') p
    JOIN read_parquet('{data}/pulse_repwgt.parquet') r
      USING (SCRAM, WEEK)
    WHERE p.WEEK IN (52, 63)
),
long AS (
    UNPIVOT j ON COLUMNS('^PWEIGHT[0-9]+$')
    INTO NAME rep_name VALUE w
),
est AS (
    SELECT WEEK, sum(w0 * num) / sum(w0 * den) AS theta
    FROM j
    GROUP BY WEEK
),
rep AS (
    SELECT WEEK, sum(w * num) / sum(w * den) AS repval
    FROM long
    GROUP BY WEEK, rep_name
),
se AS (
    SELECT
        e.WEEK,
        e.theta,
        sqrt(sum((r.repval - e.theta) * (r.repval - e.theta)) / (80.0 * 0.25)) AS se
    FROM est e
    JOIN rep r ON r.WEEK = e.WEEK
    GROUP BY e.WEEK, e.theta
)
SELECT
    52 AS from_week,
    63 AS to_week,
    round(100.0 * a.theta, 3) AS week52_pct,
    round(100.0 * b.theta, 3) AS week63_pct,
    round(100.0 * (b.theta - a.theta), 3) AS change_pp,
    round(100.0 * sqrt(a.se * a.se + b.se * b.se), 4) AS se_change_pp,
    round(100.0 * CAST(1.6448536269514722 AS DOUBLE) * sqrt(a.se * a.se + b.se * b.se), 4) AS moe90_change_pp,
    round(100.0 * (b.theta - a.theta - CAST(1.6448536269514722 AS DOUBLE) * sqrt(a.se * a.se + b.se * b.se)), 3) AS ci90_low_pp,
    round(100.0 * (b.theta - a.theta + CAST(1.6448536269514722 AS DOUBLE) * sqrt(a.se * a.se + b.se * b.se)), 3) AS ci90_high_pp,
    round((b.theta - a.theta) / sqrt(a.se * a.se + b.se * b.se), 3) AS z_stat,
    CASE
        WHEN abs(b.theta - a.theta) > CAST(1.6448536269514722 AS DOUBLE) * sqrt(a.se * a.se + b.se * b.se)
        THEN 'significant at 90%'
        ELSE 'not significant at 90%'
    END AS verdict
FROM se a
JOIN se b ON a.WEEK = 52 AND b.WEEK = 63;
