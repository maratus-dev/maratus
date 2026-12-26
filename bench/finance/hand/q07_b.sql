-- Second way: a balanced budget, so the revenue plan for the same year must give the same totals
select round(sum(year_2_revenue_amount) / 1e9, 3) as gross_bn,
       round(sum(year_2_revenue_amount) filter (where fundind_source_name = 'Intra-City') / 1e9, 3) as intra_city_bn,
       round(sum(year_2_revenue_amount) filter (where fundind_source_name <> 'Intra-City') / 1e9, 3) as net_bn
from read_parquet('{data}/revenue_budget.parquet')
where publication_date = '2026 06 30'
