cube(`orders`, {
  sql: `SELECT * FROM shop_orders`,

  joins: {
    customers: {
      relationship: `many_to_one`,
      sql: `${CUBE}.customer_id = ${customers.customer_id}`,
    },
  },

  dimensions: {
    order_id: { sql: `order_id`, type: `number`, primary_key: true },
    customer_id: { sql: `customer_id`, type: `number` },
    order_date: { sql: `order_date`, type: `time` },
    // Day of life: day 1 is the day of the customer's first order.
    day_of_life: { sql: `${CUBE}.order_date - ${customers.first_order_date} + 1`, type: `number` },
  },

  measures: {
    revenue_d7: {
      sql: `amount`,
      type: `sum`,
      filters: [{ sql: `${day_of_life} BETWEEN 1 AND 7` }, { sql: `${customers.lived_7_days}` }],
    },
    revenue_d30: {
      sql: `amount`,
      type: `sum`,
      filters: [{ sql: `${day_of_life} BETWEEN 1 AND 30` }, { sql: `${customers.lived_30_days}` }],
    },
    customers_with_order_on_day30: {
      sql: `customer_id`,
      type: `count_distinct`,
      filters: [{ sql: `${day_of_life} = 30` }, { sql: `${customers.lived_30_days}` }],
    },
  },
});
