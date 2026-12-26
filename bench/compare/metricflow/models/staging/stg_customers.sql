select customer_id, first_order_date, acq_campaign_id, country from {{ source('shop', 'customers') }}
