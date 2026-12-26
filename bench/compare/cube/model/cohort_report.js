view(`cohort_report`, {
  cubes: [
    {
      join_path: customers,
      includes: [`cohort_month`, `first_order_date`, `as_of`, `new_customers`, `arpu_d7`, `arpu_d30`, `arpu_d30_no_whales`, `retention_day30`],
    },
  ],
});
