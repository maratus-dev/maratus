WITH sma_10002_cte AS (
  SELECT
    DATE_TRUNC('day', first_order_date) AS first_order_date__day
    , DATE_TRUNC('month', first_order_date) AS first_order_date__month
    , DATE_TRUNC('day', first_order_date) AS customer__first_order_date__day
    , DATE_TRUNC('month', first_order_date) AS customer__first_order_date__month
    , customer_id AS customer
    , customer_id AS __new_customers
    , customer_id AS __customers_d7
    , customer_id AS __customers_d30
  FROM "shop"."main"."stg_customers" customers_src_10000
)

, sma_10003_cte AS (
  SELECT
    DATE_TRUNC('day', order_date) AS order__order_date__day
    , customer_id AS customer
    , amount AS __revenue_d7
    , amount AS __revenue_d30
    , customer_id AS __retained_day30
  FROM "shop"."main"."stg_orders" orders_src_10000
)

, cm_19_cte AS (
  SELECT
    customer__first_order_date__month
    , COUNT(DISTINCT customers_d30) AS customers_d30
  FROM (
    SELECT
      customer__first_order_date__day
      , customer__first_order_date__month
      , __customers_d30 AS customers_d30
    FROM sma_10002_cte
  ) subq_43
  WHERE (
    customer__first_order_date__day <= date '2026-03-20' - 29
  ) AND (
    customer__first_order_date__day between '2026-01-01' and '2026-03-31'
  )
  GROUP BY
    customer__first_order_date__month
)

, sma_10001_cte AS (
  SELECT
    customer_id AS customer
    , date_trunc('month', first_order_date) AS cohort
    , revenue_d30 AS customer_score__score_d30
    , revenue_d30 AS __whale_threshold_d30
    , revenue_d30 AS __revenue_d30_no_whales
    , customer_id AS __customers_d30_no_whales
  FROM "shop"."main"."customer_d30_scores" customer_d30_scores_src_10000
)

SELECT
  COALESCE(subq_14.customer__first_order_date__month, subq_31.customer__first_order_date__month, subq_48.customer__first_order_date__month, subq_65.customer__first_order_date__month, subq_77.customer__first_order_date__month) AS customer__first_order_date__month
  , MAX(subq_14.new_customers) AS new_customers
  , MAX(CAST(subq_31.revenue_d7 AS DOUBLE) / CAST(NULLIF(subq_31.customers_d7, 0) AS DOUBLE)) AS arpu_d7
  , MAX(CAST(subq_48.revenue_d30 AS DOUBLE) / CAST(NULLIF(subq_48.customers_d30, 0) AS DOUBLE)) AS arpu_d30
  , MAX(CAST(subq_65.revenue_d30_no_whales AS DOUBLE) / CAST(NULLIF(subq_65.customers_d30_no_whales, 0) AS DOUBLE)) AS arpu_d30_no_whales
  , MAX(CAST(subq_77.retained_day30 AS DOUBLE) / CAST(NULLIF(subq_77.customers_d30, 0) AS DOUBLE)) AS retention_day30
FROM (
  SELECT
    customer__first_order_date__month
    , COUNT(DISTINCT new_customers) AS new_customers
  FROM (
    SELECT
      customer__first_order_date__day
      , customer__first_order_date__month
      , __new_customers AS new_customers
    FROM sma_10002_cte
  ) subq_10
  WHERE customer__first_order_date__day between '2026-01-01' and '2026-03-31'
  GROUP BY
    customer__first_order_date__month
) subq_14
FULL OUTER JOIN (
  SELECT
    COALESCE(subq_24.customer__first_order_date__month, subq_30.customer__first_order_date__month) AS customer__first_order_date__month
    , MAX(subq_24.revenue_d7) AS revenue_d7
    , MAX(subq_30.customers_d7) AS customers_d7
  FROM (
    SELECT
      customer__first_order_date__month
      , SUM(revenue_d7) AS revenue_d7
    FROM (
      SELECT
        sma_10003_cte.order__order_date__day AS order__order_date__day
        , sma_10002_cte.first_order_date__day AS customer__first_order_date__day
        , sma_10002_cte.first_order_date__month AS customer__first_order_date__month
        , sma_10003_cte.__revenue_d7 AS revenue_d7
      FROM sma_10003_cte
      LEFT OUTER JOIN
        sma_10002_cte
      ON
        sma_10003_cte.customer = sma_10002_cte.customer
    ) subq_20
    WHERE (
      customer__first_order_date__day <= date '2026-03-20' - 6
      and order__order_date__day >= customer__first_order_date__day
      and order__order_date__day <= customer__first_order_date__day + interval 6 day
    ) AND (
      customer__first_order_date__day between '2026-01-01' and '2026-03-31'
    )
    GROUP BY
      customer__first_order_date__month
  ) subq_24
  FULL OUTER JOIN (
    SELECT
      customer__first_order_date__month
      , COUNT(DISTINCT customers_d7) AS customers_d7
    FROM (
      SELECT
        customer__first_order_date__day
        , customer__first_order_date__month
        , __customers_d7 AS customers_d7
      FROM sma_10002_cte
    ) subq_26
    WHERE (
      customer__first_order_date__day <= date '2026-03-20' - 6
    ) AND (
      customer__first_order_date__day between '2026-01-01' and '2026-03-31'
    )
    GROUP BY
      customer__first_order_date__month
  ) subq_30
  ON
    subq_24.customer__first_order_date__month = subq_30.customer__first_order_date__month
  GROUP BY
    COALESCE(subq_24.customer__first_order_date__month, subq_30.customer__first_order_date__month)
) subq_31
ON
  subq_14.customer__first_order_date__month = subq_31.customer__first_order_date__month
FULL OUTER JOIN (
  SELECT
    COALESCE(subq_41.customer__first_order_date__month, cm_19_cte.customer__first_order_date__month) AS customer__first_order_date__month
    , MAX(subq_41.revenue_d30) AS revenue_d30
    , MAX(cm_19_cte.customers_d30) AS customers_d30
  FROM (
    SELECT
      customer__first_order_date__month
      , SUM(revenue_d30) AS revenue_d30
    FROM (
      SELECT
        sma_10003_cte.order__order_date__day AS order__order_date__day
        , sma_10002_cte.first_order_date__day AS customer__first_order_date__day
        , sma_10002_cte.first_order_date__month AS customer__first_order_date__month
        , sma_10003_cte.__revenue_d30 AS revenue_d30
      FROM sma_10003_cte
      LEFT OUTER JOIN
        sma_10002_cte
      ON
        sma_10003_cte.customer = sma_10002_cte.customer
    ) subq_37
    WHERE (
      customer__first_order_date__day <= date '2026-03-20' - 29
      and order__order_date__day >= customer__first_order_date__day
      and order__order_date__day <= customer__first_order_date__day + interval 29 day
    ) AND (
      customer__first_order_date__day between '2026-01-01' and '2026-03-31'
    )
    GROUP BY
      customer__first_order_date__month
  ) subq_41
  FULL OUTER JOIN
    cm_19_cte
  ON
    subq_41.customer__first_order_date__month = cm_19_cte.customer__first_order_date__month
  GROUP BY
    COALESCE(subq_41.customer__first_order_date__month, cm_19_cte.customer__first_order_date__month)
) subq_48
ON
  COALESCE(subq_14.customer__first_order_date__month, subq_31.customer__first_order_date__month) = subq_48.customer__first_order_date__month
FULL OUTER JOIN (
  SELECT
    customer__first_order_date__month
    , SUM(revenue_d30_no_whales) AS revenue_d30_no_whales
    , COUNT(DISTINCT customers_d30_no_whales) AS customers_d30_no_whales
  FROM (
    SELECT
      subq_53.first_order_date__day AS customer__first_order_date__day
      , subq_53.first_order_date__month AS customer__first_order_date__month
      , subq_51.customer_score__score_d30 AS customer_score__score_d30
      , subq_59.cohort__whale_threshold_d30 AS cohort__whale_threshold_d30
      , subq_51.__revenue_d30_no_whales AS revenue_d30_no_whales
      , subq_51.__customers_d30_no_whales AS customers_d30_no_whales
    FROM (
      SELECT
        customer
        , cohort
        , customer_score__score_d30
        , __revenue_d30_no_whales
        , __customers_d30_no_whales
      FROM sma_10001_cte
    ) subq_51
    LEFT OUTER JOIN (
      SELECT
        first_order_date__day
        , first_order_date__month
        , customer
      FROM sma_10002_cte
    ) subq_53
    ON
      subq_51.customer = subq_53.customer
    LEFT OUTER JOIN (
      SELECT
        cohort
        , PERCENTILE_CONT(0.99) WITHIN GROUP (ORDER BY (__whale_threshold_d30)) AS cohort__whale_threshold_d30
      FROM sma_10001_cte
      GROUP BY
        cohort
    ) subq_59
    ON
      subq_51.cohort = subq_59.cohort
  ) subq_61
  WHERE (
    customer_score__score_d30 <= cohort__whale_threshold_d30
  ) AND (
    customer__first_order_date__day between '2026-01-01' and '2026-03-31'
  )
  GROUP BY
    customer__first_order_date__month
) subq_65
ON
  COALESCE(subq_14.customer__first_order_date__month, subq_31.customer__first_order_date__month, subq_48.customer__first_order_date__month) = subq_65.customer__first_order_date__month
FULL OUTER JOIN (
  SELECT
    COALESCE(subq_75.customer__first_order_date__month, cm_19_cte.customer__first_order_date__month) AS customer__first_order_date__month
    , MAX(subq_75.retained_day30) AS retained_day30
    , MAX(cm_19_cte.customers_d30) AS customers_d30
  FROM (
    SELECT
      customer__first_order_date__month
      , COUNT(DISTINCT retained_day30) AS retained_day30
    FROM (
      SELECT
        sma_10003_cte.order__order_date__day AS order__order_date__day
        , sma_10002_cte.first_order_date__day AS customer__first_order_date__day
        , sma_10002_cte.first_order_date__month AS customer__first_order_date__month
        , sma_10003_cte.__retained_day30 AS retained_day30
      FROM sma_10003_cte
      LEFT OUTER JOIN
        sma_10002_cte
      ON
        sma_10003_cte.customer = sma_10002_cte.customer
    ) subq_71
    WHERE (
      customer__first_order_date__day <= date '2026-03-20' - 29
      and order__order_date__day = customer__first_order_date__day + interval 29 day
    ) AND (
      customer__first_order_date__day between '2026-01-01' and '2026-03-31'
    )
    GROUP BY
      customer__first_order_date__month
  ) subq_75
  FULL OUTER JOIN
    cm_19_cte
  ON
    subq_75.customer__first_order_date__month = cm_19_cte.customer__first_order_date__month
  GROUP BY
    COALESCE(subq_75.customer__first_order_date__month, cm_19_cte.customer__first_order_date__month)
) subq_77
ON
  COALESCE(subq_14.customer__first_order_date__month, subq_31.customer__first_order_date__month, subq_48.customer__first_order_date__month, subq_65.customer__first_order_date__month) = subq_77.customer__first_order_date__month
GROUP BY
  COALESCE(subq_14.customer__first_order_date__month, subq_31.customer__first_order_date__month, subq_48.customer__first_order_date__month, subq_65.customer__first_order_date__month, subq_77.customer__first_order_date__month)
ORDER BY customer__first_order_date__month
