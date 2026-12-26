-- Agencies that ended every one of FY2021-FY2025 above their adopted budget (dollars -> millions).
-- Fiscal year N: the June publication labelled N+1, whose adopted and modified columns are year N.
with e as (
    select fiscal_year - 1 as fy, agency_number, max(agency_name) as agency,
           sum(adopted_budget_amount) as adopted, sum(current_modified_budget_amount) as final_modified
    from read_parquet('{data}/expense_budget.parquet')
    where month(publication_date) = 6 and fiscal_year between 2022 and 2026
      and publication_date = make_date(fiscal_year - 1, month(publication_date), day(publication_date))
    group by 1, 2
),
g as (
    select agency_number, arg_max(agency, fy) as agency, count(*) as years,
           count(*) filter (where final_modified > adopted) as years_above,
           sum(adopted) as adopted, sum(final_modified) as final_modified,
           min(100.0 * (final_modified - adopted) / nullif(adopted, 0)) as min_pct,
           max(100.0 * (final_modified - adopted) / nullif(adopted, 0)) as max_pct
    from e group by agency_number
)
select agency_number, agency, round(adopted / 1e6) as adopted_5y_m, round(final_modified / 1e6) as final_5y_m,
       round((final_modified - adopted) / 1e6) as added_m, round(100.0 * (final_modified - adopted) / adopted, 1) as added_pct,
       round(min_pct, 1) as smallest_year_pct, round(max_pct, 1) as largest_year_pct
from g
where years = 5 and years_above = 5
order by final_modified - adopted desc, agency_number
