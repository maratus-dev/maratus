cube(`customers`, {
  sql: `SELECT * FROM shop_customers`,

  joins: {
    orders: {
      relationship: `one_to_many`,
      sql: `${CUBE}.customer_id = ${orders}.customer_id`,
    },
  },

  dimensions: {
    customer_id: { sql: `customer_id`, type: `number`, primary_key: true },
    first_order_date: { sql: `first_order_date`, type: `time` },
    // The cohort. `first_order_date` with granularity `month` gives the same numbers.
    cohort_month: { sql: `DATE_TRUNC('month', ${CUBE}.first_order_date)`, type: `time` },

    // Query-time parameter: filter `customers.as_of equals 'YYYY-MM-DD'`.
    // Its own WHERE condition renders as `(?) = ?`, always true; the value is read by FILTER_PARAMS below.
    as_of: { sql: `${FILTER_PARAMS.customers.as_of.filter((v) => v)}`, type: `string` },
    // A customer has lived n full days by as_of (true for everybody when no as_of is given).
    lived_7_days: {
      sql: `${FILTER_PARAMS.customers.as_of.filter((v) => `${CUBE}.first_order_date <= CAST(${v} AS DATE) - 6`)}`,
      type: `boolean`,
    },
    lived_30_days: {
      sql: `${FILTER_PARAMS.customers.as_of.filter((v) => `${CUBE}.first_order_date <= CAST(${v} AS DATE) - 29`)}`,
      type: `boolean`,
    },
  },

  measures: {
    new_customers: { type: `count` },
    customers_d7: { type: `count`, filters: [{ sql: `${lived_7_days}` }] },
    customers_d30: { type: `count`, filters: [{ sql: `${lived_30_days}` }] },

    arpu_d7: { type: `number`, sql: `${orders.revenue_d7} / NULLIF(${customers_d7}, 0)` },
    arpu_d30: { type: `number`, sql: `${orders.revenue_d30} / NULLIF(${customers_d30}, 0)` },
    retention_day30: { type: `number`, sql: `CAST(${orders.customers_with_order_on_day30} AS DOUBLE) / NULLIF(${customers_d30}, 0)` },

    // Whale trim. Score = a customer's revenue on days 1..30 (orders.revenue_d30 at customer grain);
    // threshold = 0.99 quantile of the scores within the query's group (the cohort month);
    // whales (score > threshold) leave both the revenue and the customer count.
    p99_score_d30: {
      multi_stage: true,
      type: `number_agg`,
      sql: `QUANTILE_CONT(${orders.revenue_d30}, 0.99)`,
      grain: { include: [customer_id] },
    },
    // The same threshold, computed without customer_id and repeated on every customer of the group.
    p99_score_d30_per_group: {
      multi_stage: true,
      type: `max`,
      sql: `${p99_score_d30}`,
      grain: { exclude: [customer_id] },
    },
    revenue_d30_no_whales: {
      multi_stage: true,
      type: `number_agg`,
      sql: `SUM(CASE WHEN ${orders.revenue_d30} <= ${p99_score_d30_per_group} THEN ${orders.revenue_d30} END)`,
      grain: { include: [customer_id] },
    },
    customers_d30_no_whales: {
      multi_stage: true,
      type: `number_agg`,
      sql: `COUNT(CASE WHEN ${orders.revenue_d30} <= ${p99_score_d30_per_group} THEN 1 END)`,
      grain: { include: [customer_id] },
    },
    arpu_d30_no_whales: {
      multi_stage: true,
      type: `number`,
      sql: `${revenue_d30_no_whales} / NULLIF(${customers_d30_no_whales}, 0)`,
    },
  },
});
