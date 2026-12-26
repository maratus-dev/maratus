-- One row per customer who has lived 30 days by as_of, with the whale score: revenue on days of life 1..30.
select c.customer_id, c.first_order_date, coalesce(sum(o.amount), 0) as revenue_d30
from {{ ref('stg_customers') }} as c
left join {{ ref('stg_orders') }} as o
    on o.customer_id = c.customer_id and o.order_date between c.first_order_date and c.first_order_date + 29
where c.first_order_date <= date '{{ var("as_of") }}' - 29
group by c.customer_id, c.first_order_date
