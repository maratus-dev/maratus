-- Revenue outturn: actual revenue as a share of the originally adopted budget, by category, FY2019-FY2025 (net of intra-city).
-- Adopted: the revenue budget publications labelled with the same fiscal year (their adopted column), one of them per year.
with b0 as (
    select *, coalesce(try_strptime(publication_date, '%Y %m %d'), try_strptime(publication_date, '%Y%m%d'))::date as pub
    from read_parquet('{data}/revenue_budget.parquet')
    where fiscal_year between 2019 and 2025
),
first_pub as (select fiscal_year, min(pub) as pub from b0 group by 1),
b as (
    select fiscal_year,
           case when revenue_category = 20 then '1 Taxes'
                when revenue_category in (21, 22, 23, 24, 29) then '2 Miscellaneous revenue'
                when revenue_category = 25 then '3 Federal categorical grants'
                when revenue_category = 26 then '4 State categorical grants'
                when revenue_category = 27 then '5 Other categorical grants'
                when revenue_category = 28 then '6 Unrestricted intergovernmental aid'
                when revenue_category = 60 then '7 Disallowance of grants'
                when revenue_category = 70 then '8 Transfers (capital IFA)' end as category,
           sum(adopted_budget_amount) / 1e6 as adopted
    from b0 join first_pub using (fiscal_year, pub)
    where fundind_source_name <> 'Intra-City'
    group by all
),
a as (
    select fiscal_year,
           case revenue_category when 'Taxes' then '1 Taxes' when 'Miscellaneous Revenue' then '2 Miscellaneous revenue'
                when 'Federal Categorical Grants' then '3 Federal categorical grants'
                when 'State Categorical Grants' then '4 State categorical grants'
                when 'Other Categorical Grants' then '5 Other categorical grants'
                when 'Unrestricted Intergovernmental Aid' then '6 Unrestricted intergovernmental aid'
                when 'Disallowance of Categorical Grants' then '7 Disallowance of grants'
                when 'Capital IFA' then '8 Transfers (capital IFA)' end as category,
           sum(revenue_amount) as actual
    from read_parquet('{data}/revenue_actuals.parquet')
    where fiscal_year between 2019 and 2025 and revenue_category <> 'TOTAL CITYWIDE REVENUES'
    group by all
),
j as (select fiscal_year, category, adopted, actual from a full join b using (fiscal_year, category)),
u as (
    select * from j
    union all
    select fiscal_year, '9 TOTAL', sum(adopted), sum(actual) from j group by fiscal_year
)
select category, fiscal_year, round(adopted) as adopted_m, actual as actual_m, round(actual - adopted) as better_worse_m,
       case when adopted > 0 then round(100 * actual / adopted, 1) end as outturn_pct
from u
order by category, fiscal_year
