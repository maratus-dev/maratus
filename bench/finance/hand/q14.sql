-- Who pays for the newly adopted year: revenue by funding source (dollars -> billions).
-- In the June publication labelled 2026 the new year (FY2027) is year 2 of the plan.
with r as (
    select fundind_source_name as funding_source, sum(adopted_budget_amount) as prior, sum(year_2_revenue_amount) as next
    from read_parquet('{data}/revenue_budget.parquet')
    where publication_date = '2026 06 30'
    group by 1
)
select funding_source, round(prior / 1e9, 3) as fy2026_adopted_bn, round(next / 1e9, 3) as fy2027_adopted_bn,
       case when funding_source <> 'Intra-City' then
            round(100 * next / sum(next) filter (where funding_source <> 'Intra-City') over (), 2) end as fy2027_share_of_net_pct
from r
order by next desc, funding_source
