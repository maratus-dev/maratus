select order_id, customer_id, campaign_id, order_date, amount, status from {{ source('shop', 'orders') }}
