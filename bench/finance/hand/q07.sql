-- The newly adopted expense budget by agency, gross, intra-city part and net (dollars -> billions)
with e as (
    select agency_number, agency_name, financial_plan_amount as amount,
           coalesce(trim(intra_city_purchase_code), '') <> '' as is_intra
    from read_parquet('{data}/expense_budget.parquet')
    where publication_date = (select max(publication_date) from read_parquet('{data}/expense_budget.parquet'))
),
g as (
    select agency_number, max(agency_name) as agency, sum(amount) as gross,
           coalesce(sum(amount) filter (where is_intra), 0) as intra
    from e group by agency_number
),
top as (select *, row_number() over (order by gross - intra desc, agency_number) as place from g),
o as (
    select case when place <= 10 then place else 11 end as place,
           case when place <= 10 then agency else 'ALL OTHER AGENCIES' end as agency, gross, intra
    from top
    union all
    select 99, 'TOTAL', gross, intra from top
)
select place, agency, round(sum(gross) / 1e9, 3) as gross_bn, round(sum(intra) / 1e9, 3) as intra_city_bn,
       round(sum(gross - intra) / 1e9, 3) as net_bn
from o
group by place, agency
order by place
