"""The engine against the reference evaluator (tests/reference.py) on random requests.

Hypothesis draws requests from the shop model extended with every kind of measure and modifier; a failing request is
shrunk to a small one. Each test draws EXAMPLES requests (150) in parts of some 15 (drawn_parts.py), parametrized, so that xdist runs
the parts of one test at once; the requests written out as @case are dealt out to the parts.

    DIFFTEST=quick pytest ...                  # 20 requests a test: while iterating
    pytest ...                                 # the full profile, 150 a test: before a merge
    DIFFTEST_EXAMPLES=2000 pytest tests/test_differential.py   # a longer run (DIFFTEST_SHARDS: the parts)
    DIFFTEST=nightly pytest -n auto -m "not database"   # 2000 requests a test, shrinking on DuckDB
"""
from __future__ import annotations

import copy
import datetime as dt
import itertools
import json
import re
import warnings

import pytest
import yaml
from backends import TooManyStages
from conftest import MODEL
from drawn_parts import EXAMPLES, parts, run_part
from hypothesis import assume, event, reject
from hypothesis import strategies as st
from hypothesis.control import current_build_context
from reference import Data, Evaluator, Refused, Resolver, with_roles

from maratus import Engine, ModelError, QueryError, build
from maratus.as_of_data import dated_by_data
from maratus.drill import compile_rows
from maratus.request_sort import sort_items

EXTRA = {
    # the events again, their times instants (TIMESTAMP WITH TIME ZONE), read in the model's zone (SEMANTICS section 15):
    # an event early in the morning in UTC is on the day before in New York, and the clocks go forward on 8 March 2026
    # (a zone that is neither UTC nor the machine's, so that a database reading the instant in its session's zone differs)
    # ... and a table of groups (23 Dec 2026): a visit made of its events, two of which may be at one moment, one without a time
    # ... and a union (23 Dec 2026): the events and the orders of a customer as one table, an amount only on the orders
    "tables": {"events_tz": {"zoned": ["event_time"]},
               # tips that mean none was asked for: read as empty, by the engine in its SQL, by the reference in the rows (23 Dec 2026)
               "orders": {"missing": {"tip": [0.5, 1, 1.25, 2, 2.75, 3, 4.5]}},
               "doings": {"union": {"column": "log", "columns": ["ts", "customer_id", "what", "campaign_id", "worth"], "parts": {
                   "seen": {"table": "events", "columns": {"ts": "event_time", "what": "event_type", "worth": None}, "where": "event_type <> 'cart'"},
                   "bought": {"table": "orders", "columns": {"ts": "CAST(order_date AS TIMESTAMP)", "what": "status", "worth": "amount"}}}}},
               # ... and a table given by SQL (23 Dec 2026): a customer's first order and how many there are, over all days whatever as_of is
               "habits": {"key": "customer_id", "sql": "SELECT customer_id, min(order_date) AS since, count(*) AS bought FROM {orders} WHERE customer_id IS NOT NULL GROUP BY customer_id"},
               "visits_made": {"groups": {"of": "events", "per": "visit_id", "order": ["event_time", "event_id"], "columns": {
                   "started": {"agg": "min", "expr": "event_time"}, "opened_by": {"agg": "first", "expr": "event_type"},
                   "last_done": {"agg": "last", "expr": "event_type", "where": "event_type <> 'view'"}, "steps": {"agg": "count"},
                   "products_seen": {"agg": "count_distinct", "expr": "product_id"}, "visitor": {"agg": "last", "expr": "customer_id"},
                   "closed_with": {"agg": "last", "expr": "CASE WHEN event_type <> 'cart' THEN event_type END", "skip_empty": False}}}},
               "sittings_made": {"groups": {"of": "visits_tz", "per": "sitting", "columns": {"events": {"agg": "count"}}}},
               # the episodes of a fact of intervals (23 Dec 2026): a customer's subscriptions no more than ten days apart, until the last of them ends
               "memberships": {"groups": {"of": "terms", "per": "membership", "order": ["started_on", "subscription_id"], "columns": {
                   "since": {"agg": "min", "expr": "started_on"}, "until": {"agg": "end"}, "member": {"agg": "min", "expr": "customer_id"},
                   "terms": {"agg": "count"}, "last_plan": {"agg": "last", "expr": "plan"}, "basic_until": {"agg": "end", "where": "plan = 'basic'"}}}}},
    "facts": {"events": {"table": "events", "date": "event_time", "entity": "customer_id",
                         "joins": {"campaigns": "campaign_id", "products": "product_id", "visits_made": "visit_id", "habits": "customer_id"}},
              "habits": {"table": "habits", "date": "since", "entity": "customer_id"},
              "visits_made": {"table": "visits_made", "date": "started", "entity": "visitor"},
              "doings": {"table": "doings", "date": "ts", "time": "ts", "entity": "customer_id", "joins": {"campaigns": "campaign_id"}},
              "visits_tz": {"table": "events_tz", "date": "event_time", "entity": "customer_id",
                            # sessions of instants (23 Dec 2026), and ones that end at the midnight of the zone read
                            "sessions": {"sitting": "2 hours", "day_sitting": {"pause": "2 hours", "cut": "day"}},
                            "joins": {"campaigns": "campaign_id", "products": "product_id", "sittings_made": "sitting"}},
              # sales by the day of the books, with the time of the till beside it: on another day, or empty (22 Dec 2026)
              "till_sales": {"table": "till_sales", "date": "booked", "time": "sold_at", "entity": "customer_id", "joins": {"campaigns": "campaign_id"}},
              # the orders by the day of their refund, else of the order; by the order, else the refund: dates as SQL (23 Dec 2026)
              "settled": {"table": "orders", "date": "coalesce(refunded_on, order_date)", "dates": {"known": "coalesce(order_date, refunded_on)"},
                          "entity": "customer_id", "joins": {"campaigns": "campaign_id"}},
              # the tickets held at most to the end of the third day after their opening: ended by it, or closed before
              "tickets_run": {"table": "tickets", "from": "opened_at", "to": "closed_at", "latest_end": "CAST(opened_at AS DATE) + 3", "entity": "customer_id"},
              "terms": {"table": "subscriptions", "from": "started_on", "to": "ended_on", "entity": "customer_id",
                        "sessions": {"membership": "10 days", "paid_membership": {"pause": "0 days", "where": "plan <> 'legacy'"}}, "joins": {"memberships": "membership"}},
              "memberships": {"table": "memberships", "from": "since", "to": "until", "entity": "member"},
              # facts without a date (15 Dec 2026): the customers as they are, the list of plans (no entity); on no day
              "undated_accounts": {"table": "customers", "entity": "customer_id", "joins": {"acq_campaigns": "acq_campaign_id"}},
              "plan_list": {"table": "plans"}},
    "dimensions": {
        "tz_hour": {"table": "events_tz", "expr": "hour(event_time)"},      # the hour of an instant, in the model's zone
        "opened_by": {"table": "visits_made"}, "last_done": {"table": "visits_made"}, "closed_with": {"table": "visits_made"}, "visit_steps": {"table": "visits_made", "expr": "steps"},
        "sitting_steps": {"table": "sittings_made", "expr": "events"},
        "terms_of": {"table": "memberships", "expr": "terms"}, "last_plan": {"table": "memberships"},
        "bought_ever": {"table": "habits", "expr": "bought"},
        "log": {"table": "doings"}, "done_first": {"fact": "doings", "expr": "what", "take": "first"},
        "acq_up": {"table": "acq_campaigns", "expr": "upper(channel)"},     # an expression on a role, not a column
        "channel_or": {"table": "campaigns", "expr": "coalesce(channel, 'none')"},     # a value over an empty column, none for a campaign that is not there
        "amount": {"table": "orders", "expr": "amount"},                    # a number, for `between`
        "tip_band": {"table": "orders", "expr": "CASE WHEN tip >= 2.5 THEN 'high' WHEN tip >= 0 THEN 'low' END"},      # a column with codes
        # dimensions from measures: zeros (no paid order), no life window (up to as_of), not additive (empty without rows)
        "paid_orders_d7": {"measure": "orders@D7@paid"},
        "spent": {"measure": "revenue"},
        "tipped": {"measure": "tips"},                                       # 0 without orders, empty for orders without tips
        "median_d30": {"measure": "median_order@life(0, 29)"},
        "usd_spent": {"measure": "revenue_usd"},                             # a value per customer read through a rate
        # ... of any measure: a formula, trimmed, shifted, nested, per a visit, in bins
        "loyal_band": {"measure": "loyal_revenue", "bins": [0, 200, 500]}, "loyal_third": {"measure": "loyal_revenue", "bins": {"quantiles": 3}},      # a base measure with a guard
        "aov_each": {"measure": "arpu@D7", "bins": [0, 40, 120.5, 300]},
        "spent_kept": {"measure": "revenue@no_whales"},
        "amount_band": {"table": "orders", "expr": "amount", "bins": [20, 40, 120.5, 300]},     # a column in bins
        # ... that leaves a customer out (empty for them): a condition on the customer's own dimensions; a bin below 50
        "aov_de": {"measure": "aov@de", "bins": [50, 100, 200]},
        "orders_acq": {"measure": "orders@acq_paid"},
        "kept_orders": {"measure": "orders@no_whales"},                     # counts: keys that do not depend on a sum's last bit
        "spent_before": {"measure": "revenue@shift(-1, month)"},
        "aov_median_d30": {"measure": "median_aov@D30"},
        "visit_aov": {"measure": "aov@completed", "per": "visit", "bins": [0, 100]},
        "orders_not_vip": {"measure": "orders_each@not_vip"},              # empty, not 0, for a customer one of whose segments is vip
        "days_held": {"measure": "subscription_days", "bins": [0, 30, 90]},  # ... of a state: read on as_of
        "last_order": {"measure": "last_order_day"},                        # recency: read against {as_of} in a condition
        # the first and the last value per customer (15 Dec 2026): through a join, the smallest value on a tie of one
        # day; the last with ties the model orders; of a fact of intervals; of a zoned time in the model's zone
        "first_channel": {"fact": "orders", "table": "campaigns", "expr": "channel", "take": "first"},
        "last_status": {"fact": "orders", "expr": "status", "take": "last", "ties": ["amount desc", "order_id"]},
        "first_plan": {"fact": "subscriptions", "expr": "plan", "take": "first"},
        "last_event_tz": {"fact": "visits_tz", "expr": "event_type", "take": "last"},
        # dimensions over dimensions: of two tables through two routes, of dimensions from measures and a first value, nested, {as_of}
        "same_channel": {"expr": "CASE WHEN {channel} = {acq_channel} THEN 'same' WHEN {channel} IS NULL OR {acq_channel} IS NULL THEN 'unknown' ELSE 'other' END"},
        "spender": {"expr": "CASE WHEN {paid_orders_d7} >= 1 THEN 'paid' WHEN round({spent}, 2) > 300 THEN 'big' WHEN {first_channel} = 'paid' THEN 'came paid' ELSE 'other' END"},
        "spender_country": {"expr": "{spender} || '/' || coalesce({country}, '?')"},
        "late": {"expr": "CASE WHEN {as_of} >= DATE '2026-04-01' THEN {status} ELSE 'early' END"},
        # ... counted in the request's period, in dates of its own, in whole months around the request's period; per a
        # value of a dimension in the period; in bins of one width (from 0, from a first edge with a bin below it);
        # pinned to another anchor (the sign-up week)
        "period_orders": {"measure": "orders", "period": "request"},
        "period_aov": {"measure": "aov", "period": "request", "bins": {"width": 45, "from": 0.0005}},
        "q1_paid": {"measure": "orders@paid", "period": ["2026-01-01", "2026-03-31"]},
        "around_orders": {"measure": "orders_each", "period": {"unit": "month", "from": -1, "to": 0}},
        "period_country_buyers": {"measure": "buyers", "per": "country", "period": "request"},
        "spent_bins": {"measure": "revenue", "bins": {"width": 250, "from": 100.0005}},
        "order_pairs": {"measure": "orders", "bins": {"width": 2}},
        # groups by quantiles (23 Dec 2026): ties of whole numbers, a formula, a trim that leaves customers out, per a visit, among some customers
        "spent_group": {"measure": "revenue", "bins": {"quantiles": 4}},
        "busy_group": {"measure": "orders@paid", "period": "request", "bins": {"quantiles": [0.5, 0.8]}},
        "aov_group": {"measure": "aov@no_whales", "bins": {"quantiles": 3}},
        "visit_group": {"measure": "orders", "per": "visit", "bins": {"quantiles": 2}},
        # ... among some customers, by a value some of them have not (left out by the trim, no order): they are not among those ranked
        "kept_group": {"measure": "aov@no_whales", "bins": {"quantiles": 2, "among": {"q1_paid": {"gt": 0}}}},
        "came_group": {"measure": "orders", "bins": {"quantiles": 3, "among": {"first_channel": ["paid", "organic"], "q1_paid": {"gt": 0}}}},
        # ... over the customers most like the row's (23 Dec 2026): ties of whole numbers, by a sum, of one kind, among some, within a distance
        "peers_spent": {"measure": "revenue", "agg": "avg", "peers": {"alike_in": "period_orders", "nearest": 3}},
        "peers_paid": {"measure": "orders@paid", "period": "request", "agg": "sum", "peers": {"alike_in": "spent", "nearest": 2, "within": 60.5, "same": ["first_channel"]}},
        "peers_aov": {"measure": "aov", "agg": "count", "peers": {"alike_in": "around_orders", "within": 1, "same": "same_start", "among": {"q1_paid": {"gt": 0}}}},
        "same_start": {"expr": "coalesce({first_channel}, 'none')"},
        "signup_d7": {"measure": "orders@D7@anchor(signup)"},
    },
    "measures": {
        "tz_events": {"fact": "visits_tz", "agg": "count"},
        "sittings": {"fact": "visits_tz", "agg": "count_distinct", "expr": "sitting"},
        "day_sittings": {"fact": "visits_tz", "agg": "count_distinct", "expr": "day_sitting"},
        "sold_n": {"fact": "till_sales", "agg": "count"},
        "settled_amount": {"fact": "settled", "agg": "sum", "expr": "amount"},
        "settled_n": {"fact": "settled", "agg": "count", "date": "known"},
        "visits_n": {"fact": "visits_made", "agg": "count"},
        "members": {"fact": "memberships", "agg": "count"}, "members_left": {"fact": "memberships", "agg": "count", "read": "ended"},
        "members_basic": {"fact": "memberships", "agg": "count", "read": "touching", "where": "basic_until IS NOT NULL"},
        "terms_held": {"fact": "terms", "agg": "count", "read": "each_day", "where": "paid_membership IS NOT NULL"},
        "habits_n": {"fact": "habits", "agg": "count"},
        "bought_most": {"fact": "habits", "agg": "max", "expr": "bought"},
        "doings_n": {"fact": "doings", "agg": "count"},
        "doers": {"fact": "doings", "agg": "count_distinct", "expr": "customer_id"},
        "worth": {"fact": "doings", "agg": "sum", "expr": "worth"},
        "doings_each": {"agg": "avg", "of": "doings_n", "per": "entity"},
        "products_seen": {"fact": "visits_made", "agg": "avg", "expr": "products_seen", "where": "last_done IS NOT NULL"},
        "tz_pace": {"expr": "tz_events / nullif(tz_viewers, 0)"},
        "tz_pace_each": {"agg": "avg", "of": "tz_pace", "per": "entity"},     # a nested measure of instants, over a formula
        "undated_accounts": {"fact": "undated_accounts", "agg": "count"},                  # facts without a date: what reads a date has no link to them
        "undated_de": {"fact": "undated_accounts", "agg": "count", "where": "country = 'DE'"},
        "plans_listed": {"fact": "plan_list", "agg": "count_distinct", "expr": "tier"},
        "undated_channel": {"agg": "max", "of": "undated_accounts", "per": "acq_channel"},
        "tz_viewers": {"fact": "visits_tz", "agg": "count_distinct", "expr": "customer_id", "where": "event_type = 'view'"},
        "tz_evening": {"fact": "visits_tz", "agg": "count", "where": "hour(event_time) >= 20"},
        # orders by the campaign that brought the customer, read by the names of the order's own (`via`); on another date; a state so
        "brought": {"fact": "orders", "agg": "count", "via": {"campaigns": "acq_campaigns"}},
        "brought_paid": {"fact": "orders", "agg": "sum", "expr": "amount", "where": "{channel} = 'paid'", "via": {"campaigns": "acq_campaigns"}},
        "brought_back": {"fact": "orders", "date": "refunded", "agg": "count", "where": "refunded_on IS NOT NULL", "via": {"campaigns": "acq_campaigns"}},
        "brought_wallet": {"fact": "wallet", "agg": "sum", "expr": "balance", "read": "closing", "via": {"campaigns": "acq_campaigns"}},
        "brought_less": {"expr": "brought - orders"},
        "avg_order": {"fact": "orders", "agg": "avg", "expr": "amount"},
        "last_order_day": {"fact": "orders", "agg": "max", "expr": "order_date"},
        "late_orders": {"fact": "orders", "agg": "count", "where": "order_date > {as_of} - 20"},     # the request's as_of in a condition
        "max_order": {"fact": "orders", "agg": "max", "expr": "amount"},
        "min_spend": {"fact": "spend", "agg": "min", "expr": "cost"},
        "refunds": {"fact": "orders", "agg": "count", "where": "{status} = 'refunded'"},
        "big_orders": {"fact": "orders", "agg": "count", "expr": "CASE WHEN amount > 100 THEN order_id END"},
        "revenue_by_day": {"fact": "orders", "agg": "sum", "expr": "amount", "life": False},
        "tip_share": {"expr": "tips / nullif(revenue, 0)"},           # tips: empty in January, where orders have no tip
        "spread": {"expr": "max_order - avg_order"},
        "orders_each": {"expr": "orders + 0"},                       # a formula: a dimension from it may read a filter through a bridge
        "mixed": {"expr": "arpu@D7 + revenue@share(paid)"},
        "week2": {"expr": "buyers@life(7,13) / nullif(new_customers@life( 7 , 13 ), 0)"},   # spaces inside the arguments
        # nested: per entity, per a dimension of the fact, of a joined table, of the entity; with modifiers inside
        "orders_d30_each": {"agg": "count", "of": "orders@life(0, 29)", "per": "entity"},
        "median_status": {"agg": "median", "of": "revenue@paid", "per": "status"},
        "max_channel_spend": {"agg": "max", "of": "spend", "per": "channel"},
        "sum_country": {"agg": "sum", "of": "big_orders", "per": "country"},
        "tips_each": {"agg": "avg", "of": "tips", "per": "entity"},
        "min_trimmed": {"agg": "min", "of": "revenue@no_whales", "per": "entity"},
        "per_buyer_ratio": {"expr": "campaigns_per_customer / nullif(median_customer, 0)"},
        # quantiles and the standard deviation: base, nested per entity and per dimension, on a fact without an entity
        "p90_customer": {"agg": "quantile(0.9)", "of": "revenue", "per": "entity"},
        "spread_country": {"agg": "stddev", "of": "revenue", "per": "country"},
        "p25_spend": {"fact": "spend", "agg": "quantile(.25)", "expr": "cost"},
        "spend_spread": {"fact": "spend", "agg": "stddev", "expr": "cost"},
        # guards: on a base measure (over itself), with modifiers and two conditions, on a nested measure, under a formula
        "guarded_orders": {"fact": "orders", "agg": "count", "guard": "guarded_orders >= 30"},
        "guarded_arpu": {"expr": "revenue@D30 / nullif(new_customers, 0)", "guard": "new_customers >= 25 AND buyers@acq_paid >= 3"},
        "guarded_median": {"agg": "median", "of": "revenue", "per": "entity", "guard": "buyers >= 15"},
        "guarded_country": {"agg": "avg", "of": "guarded_orders", "per": "country"},      # ... asked in each group (23 Dec 2026)
        "guarded_customer": {"agg": "sum", "of": "loyal_revenue@paid", "per": "entity"},
        "loyal_revenue": {"fact": "orders", "agg": "sum", "expr": "amount", "guard": "orders >= 2"},
        "arppu_gap": {"expr": "arppu - aov"},
        # rounded in the answer, a base, a derived and a nested one; read by a formula and a nested measure as computed (23 Dec 2026)
        "cash": {"fact": "orders", "agg": "sum", "expr": "amount * 1.005", "round": 1},
        "cash_spare": {"expr": "cash - spend", "round": 2},
        "cash_each": {"agg": "avg", "of": "cash", "per": "entity", "round": 0},
        # values read through dimensions: a state per currency (none in force: no value), a measure per entity, per a
        # visit, a table the fact joins; nested per their rows; ranked by; a state of a fact of intervals reading one
        "avg_rate": {"fact": "orders", "agg": "avg", "expr": "{usd_rate}"},
        "rated_orders": {"fact": "orders", "agg": "count", "expr": "{usd_rate}"},
        "usd_p90": {"fact": "orders", "agg": "quantile(0.9)", "expr": "amount * {usd_rate}"},
        "spent_on_orders": {"fact": "orders", "agg": "sum", "expr": "{spent}"},
        "spent_max": {"fact": "orders", "agg": "max", "expr": "{spent}"},
        "spent_each": {"agg": "avg", "of": "spent_max", "per": "entity"},
        "visit_size": {"fact": "orders", "agg": "median", "expr": "{visit_orders} * amount"},
        "paid_share_of_orders": {"fact": "orders", "agg": "avg", "expr": "CASE WHEN {channel} = 'paid' THEN 1.0 ELSE 0 END"},
        "usd_each": {"agg": "median", "of": "revenue_usd", "per": "entity"},
        "mrr_de": {"fact": "subscriptions", "agg": "sum", "expr": "mrr * CASE WHEN {country} = 'DE' THEN 1 ELSE 0 END"},
        "mrr_high": {"fact": "subscriptions", "agg": "sum", "expr": "CASE WHEN {wallet_then} = 'high' THEN mrr END"},
        "de_days": {"fact": "subscriptions", "agg": "sum", "expr": "CASE WHEN {country} = 'DE' THEN 1 ELSE 0 END", "read": "each_day"},
        # the time tickets are open: each cut to the row's days (a cap on some), the longest, and that of one customer's (country's) at once (23 Dec 2026)
        "ticket_hours": {"fact": "tickets", "agg": "sum", "read": "duration", "unit": "hours"},
        "longest_ticket": {"fact": "tickets_run", "agg": "max", "read": "duration", "unit": "minutes"},
        "covered_hours": {"fact": "tickets_run", "agg": "sum", "read": "duration", "unit": "hours", "merge_overlaps": "entity"},
        "covered_country": {"fact": "tickets", "agg": "sum", "read": "duration", "unit": "days", "merge_overlaps": "country"},
        "longest_stretch": {"fact": "tickets", "agg": "max", "read": "duration", "unit": "hours", "merge_overlaps": "country"},
        # nested over a formula: per entity, a dimension, a calendar grain; two facts, a guard, a life window inside
        "arpu_each": {"agg": "avg", "of": "arpu", "per": "entity"},
        "median_aov_status": {"agg": "median", "of": "aov@paid", "per": "status"},
        "arppu_country": {"agg": "max", "of": "arppu", "per": "country"},
        "aov_week": {"agg": "min", "of": "aov", "per": "week"},
        "tips_day": {"agg": "sum", "of": "tip_share@D30", "per": "day"},
        "spent_day": {"agg": "median", "of": "orders", "per": "day"},
        # ... over a formula that reads a state or a funnel's step
        "mrr_per_sub": {"expr": "mrr / nullif(subscribers, 0)"},
        "mrr_each": {"agg": "avg", "of": "mrr_per_sub", "per": "entity"},
        "days_per_sub": {"expr": "subscription_days / nullif(subscribed, 0)"},
        "sub_days_country": {"agg": "max", "of": "days_per_sub", "per": "country"},
        "earned_per_new": {"expr": "earned / nullif(new_subscriptions + 1, 0)"},
        "mrr_day": {"agg": "avg", "of": "mrr", "per": "day"},       # ... per day: shifted by months, the days before the shift
        "earned_week": {"agg": "median", "of": "earned_per_new", "per": "week"},
        "cart_rate": {"expr": "strict_cart.carted / nullif(strict_cart.viewed, 0)"},
        "best_cart_rate": {"agg": "max", "of": "cart_rate", "per": "country"},
        "cart_rate_each": {"agg": "avg", "of": "cart_rate", "per": "entity"},
        "bought_week": {"agg": "median", "of": "purchase_conversion", "per": "week"},
        "most_carted": {"agg": "max", "of": "any_buy.carted", "per": "country"},
        "bought_each": {"agg": "sum", "of": "held_times.bought@paid", "per": "entity"},
        "slowest_cart": {"agg": "max", "of": "strict_cart.minutes", "per": "category"},
        # ... per a step of life: the best week of a cohort, an average over the weeks lived, with a dimension, of a state
        "best_week": {"agg": "max", "of": "revenue", "per": "life_week"},
        "arpu_weeks": {"agg": "avg", "of": "arpu", "per": "life_week"},
        "bracket_aov": {"agg": "median", "of": "aov@paid", "per": "life_bracket"},
        "fortnight_country": {"agg": "sum", "of": "orders", "per": ["life_fortnight", "country"]},
        "held_week": {"agg": "max", "of": "subscription_days", "per": "life_week"},
        # ... per a cohort key: the average cohort, each weighing the same (one a part of which has lived a life window is no
        # group yet), with a dimension, of a state, over a nested measure (the cohorts' best weeks)
        "cohort_arpu": {"agg": "avg", "of": "arpu@D30", "per": "cohort_month"},
        "cohort_orders": {"agg": "median", "of": "orders", "per": "cohort_week"},
        "best_cohort": {"agg": "max", "of": "revenue@D7", "per": ["cohort_month", "country"]},
        "cohort_held": {"agg": "max", "of": "subscription_days", "per": "cohort_month"},
        "cohort_best_week": {"agg": "avg", "of": "best_week", "per": "cohort_month"},
        # ... with a window over dates in the formula (every measure in it, one of two), in `of`, in a nested measure under it
        "aov_recent": {"expr": "revenue@last(1, month) / nullif(orders@last(1, month), 0)"},
        "median_recent": {"agg": "median", "of": "aov_recent", "per": "entity"},
        "week_share": {"expr": "revenue@last(7, day) / nullif(revenue, 0) + 1"},
        "week_share_each": {"agg": "avg", "of": "week_share", "per": "entity"},
        # ... beside a measure that lifts the period: a group by its own rows, a customer with none in the window too
        "recent_part": {"expr": "revenue@last(28, day) / nullif(revenue@ignore(period), 0)"},
        "recent_part_each": {"agg": "avg", "of": "recent_part", "per": "entity"},
        "is_idle": {"expr": "CASE WHEN subscribers@ignore(period) > 0 AND coalesce(orders@last(1, month), 0) = 0 THEN 1 ELSE 0 END"},
        "idle_subscribers": {"agg": "sum", "of": "is_idle", "per": "entity"},
        # ... under a `per` with a calendar grain, where the window ends at each group's period: in `of`, in a formula, over a nested
        # measure per customer, with one of days under it, trimmed in the formula
        "moving_revenue": {"agg": "avg", "of": "revenue@last(7, day)", "per": "day"},
        "rolling_aov": {"agg": "median", "of": "aov_recent", "per": "week"},
        "rolling_recent": {"agg": "avg", "of": "median_recent", "per": ["month", "country"]},
        "rolling_days": {"agg": "max", "of": "daily_revenue@to_date(month)", "per": "week"},
        "rolling_kept": {"agg": "avg", "of": "revenue@last(14, day)@no_top50", "per": "week"},
        "best_country_day": {"agg": "max", "of": "daily_revenue", "per": "country"},
        "best_recent": {"agg": "max", "of": "median_recent", "per": "country"},
        "channel_day": {"agg": "max", "of": "daily_revenue@total(country)", "per": "channel"},    # the measure under it keeps fewer keys
        "aov_mix": {"expr": "median_aov + aov"},   # a sum: a difference cancels to float noise, which `having` and `@share` would compare
        # through bridges: an event's product in several categories, a customer in several segments
        "events_n": {"fact": "events", "agg": "count"},
        "viewers": {"fact": "events", "agg": "count_distinct", "expr": "customer_id", "where": "event_type = 'view'"},
        "top_segment": {"agg": "max", "of": "revenue", "per": "segment"},
        "median_category": {"agg": "median", "of": "events_n", "per": "category"},
        # states read on one day as running totals: a sum of values some rows lack, a count of a value, a condition on a column
        "basic_mrr": {"fact": "subscriptions", "agg": "sum", "expr": "CASE WHEN plan = 'basic' THEN mrr END"},
        "closing_tickets": {"fact": "tickets", "agg": "count", "expr": "closed_at", "read": "opening"},
        "pro_before": {"fact": "subscriptions", "agg": "count", "read": "opening", "where": "plan = 'pro' AND {country} <> 'US'"},
        "customer_days": {"fact": "subscriptions", "agg": "count_distinct", "expr": "customer_id", "read": "each_day"},   # once a day
        # read at a time of day: the tickets open at the 07:00 handover, the ticket-days counted at midnight
        "open_at_7": {"fact": "tickets", "agg": "count", "at": "07:00"},
        "open_at_7_before": {"fact": "tickets", "agg": "count_distinct", "expr": "customer_id", "read": "opening", "at": "07:00"},
        "ticket_midnights": {"fact": "tickets", "agg": "count", "read": "each_day", "at": "00:00"},
        # the ends a cap made told from the rows' own ends (a tie at the cap's midnight is the row's own)
        "closed_own": {"fact": "tickets_run", "agg": "count", "read": "ended", "ended_by": "itself"},
        "closed_by_cap": {"fact": "tickets_run", "agg": "count", "read": "ended", "ended_by": "latest_end"},
    },
    "modifiers": {
        "eu": {"filters": {"country": ["DE", "FR"]}},
        "big": {"where": "{channel} = 'paid' AND {country} <> 'US'"},
        "no_frequent": {"trim": {"measure": "orders", "drop_largest": 3}},
        "no_top_loyal": {"trim": {"measure": "loyal_revenue", "drop_above": 0.8}},      # by a measure with a guard: who has none is not ranked
        "loyal_capped": {"cap": {"measure": "loyal_revenue", "quantile": 0.7}},
        "no_top50": {"trim": {"measure": "revenue", "drop_largest": 50}},
        "orders_capped": {"cap": {"measure": "orders", "quantile": 0.8}},
        "big_spender": {"where": "{spent} > 1500"},
        "two_paid": {"where": "{paid_orders_d7} >= 2 AND {country} <> 'US'"},
        "cheap_d30": {"where": "{median_d30} < 100"},
        "eur": {"filters": {"currency": "EUR"}},
        "usd_big": {"where": "{usd_spent} > 1000"},
        "no_top_usd": {"trim": {"measure": "revenue_usd", "drop_largest": 5}},
        "aov_band": {"where": "{aov_each} = 40 OR {spent_kept} > 900"},
        "was_big": {"where": "{spent_before} > 300 AND {visit_aov} >= 100"},
        "median_low": {"where": "{aov_median_d30} < 110"},
        "toys": {"filters": {"category": ["toys"]}},
        "gift_or_paid": {"where": "{category} = 'gifts' OR {channel} = 'paid'"},
        "vip": {"filters": {"segment": ["vip"]}},
        "not_vip": {"filters": {"segment": {"not": ["vip"], "every": True}}},      # a customer none of whose segments is vip
        "period_busy": {"where": "{period_orders} >= 2 OR {around_orders} >= 3"},   # dimensions of the request's period in a condition
        # ranked by a state: the MRR read on each row's day, the days held in it
        "no_top_mrr": {"trim": {"measure": "mrr", "drop_largest": 3}},
        "days_capped": {"cap": {"measure": "subscription_days", "quantile": 0.8}},
        # ranking something other than the customer: a visit (a customer's orders of a day), an agency, a country with
        # the rows without one left out; spend has no customer but has an agency
        "big_visits_out": {"trim": {"measure": "revenue", "per": "visit", "drop_above": 0.9}},
        "agency_capped": {"cap": {"measure": "revenue", "per": "agency", "quantile": 0.6}},
        "top_country_out": {"trim": {"measure": "orders", "per": "country", "drop_above": 0.6, "unranked": "drop"}},
        "known_no_whales": {"trim": {"measure": "revenue", "drop_above": 0.9, "unranked": "drop"}},     # the guests' orders left out too
        "lapsed": {"where": "{last_order} <= {as_of} - 30"},                 # recency against the request's as_of
        "came_paid": {"where": "{first_channel} = 'paid'"},                  # a first value in a condition
        "spender_big": {"filters": {"spender": ["big", "paid"]}},             # a dimension over dimensions in a modifier
        # a dimension of a state in a condition, alone and or'd with one through a bridge: on a state, read on the day read
        "low_wallet": {"where": "{wallet_then} <> 'high'"},
        "b2b_or_low": {"where": "{segment} = 'b2b' OR {wallet_then} <> 'high'"},
    },
    # funnels in a strict order and in any order, with exclusions (one through a dimension of a joined table) and times
    # to convert; held, where starts at the same second tie
    "funnels": {
        "tz_cart": {"fact": "visits_tz", "within": "1 hour", "steps": {"viewed": "event_type = 'view'", "carted": "event_type = 'cart'"},
                    "times": {"minutes": {"agg": "max", "unit": "minute"}}},
        "strict_cart": {"fact": "events", "within": "6 hours", "order": "strict", "steps": {"viewed": "event_type = 'view'", "carted": "event_type = 'cart'"},
                        "times": {"minutes": {"agg": "max", "unit": "minute"}}},
        "any_buy": {"fact": "events", "per": "session", "within": "2 hours", "order": "any",
                    "steps": {"viewed": "event_type = 'view'", "carted": "event_type = 'cart'", "bought": "event_type = 'purchase'"},
                    "exclude": {"paid_cart": "event_type = 'cart' AND {channel} = 'paid'"}, "times": {"hours": {"agg": "median"}}},
        # an exclusion that is no step: its rows are read for the count alone
        "straight": {"fact": "events", "per": "session", "within": "2 hours", "steps": {"viewed": "event_type = 'view'", "bought": "event_type = 'purchase'"},
                     "exclude": {"carted": "event_type = 'cart'"}},
        "held_times": {"fact": "events", "hold": "product", "within": "1 day",
                       "steps": {"viewed": "event_type = 'view'", "carted": "event_type = 'cart'", "bought": "event_type = 'purchase'"},
                       "exclude": {"looked": {"where": "event_type = 'view'", "between": ["carted", "bought"]}},
                       "times": {"seconds": {"agg": "quantile(0.25)", "from": "carted", "unit": "second"}, "to_cart": {"agg": "avg", "to": "carted"}}},
        # steps found by a time whose day is not the row's date
        "till": {"fact": "till_sales", "within": "7 days", "steps": {"rung": "campaign_id IS NOT NULL", "again": "sale_id % 2 = 0"},
                 "times": {"hours": {"agg": "median"}}},
    },
}
RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
for section, items in EXTRA.items():
    RAW[section].update(items)
# the order of a customer's events, two of one minute by their type; the type before each, its number within the visit
RAW["facts"]["events"].update(ties=["event_type desc", "event_id"], previous={"step_before": "event_type", "last_buy": {"expr": "CASE WHEN event_type = 'purchase' THEN product_id END", "skip_empty": True}, "place_before": "nth_step",
    # the nearest event that fits: the product carted before it, and the last through a paid campaign (23 Dec 2026, docs/design/nearest-row.md)
    "cart_before": {"expr": "product_id", "where": "event_type = 'cart'"}, "paid_before": {"expr": "event_type", "where": "{channel} = 'paid'"}},
    row_number={"nth_step": ["customer_id", "visit_id"], "nth_paid": {"per": "customer_id", "where": "{channel} = 'paid' AND event_type <> 'cart'"}})
RAW["dimensions"] |= {"step_before": {"table": "events"}, "nth_step": {"table": "events"}, "place_before": {"table": "events"}, "last_buy": {"table": "events"},
                      "cart_before": {"table": "events"}, "paid_before": {"table": "events"}, "nth_paid": {"table": "events"}}
# a sale at the till, and the next one that brought a campaign (as of a day: a sale after it is no next one)
RAW["facts"]["till_sales"].update(ties="sale_id", next={"next_brought": {"expr": "sale_id", "where": "campaign_id IS NOT NULL"}})
# the customer's other sales booked up to a week after it, and the last one before it through another campaign (docs/design/pairs-of-rows.md)
RAW["facts"]["till_sales"]["pairs"] = {
    "week_after": {"agg": "count", "where": "customer_id = this.customer_id AND booked >= this.booked AND booked < this.booked + INTERVAL 7 DAY AND sale_id <> this.sale_id"},
    "other_campaign": {"agg": "last", "expr": "campaign_id", "where": "customer_id = this.customer_id AND campaign_id <> this.campaign_id AND sale_id < this.sale_id"}}
RAW["measures"]["sold_week_after"] = {"fact": "till_sales", "agg": "sum", "expr": "week_after", "where": "coalesce(other_campaign, 0) <> 1"}
RAW["measures"]["sold_before_brought"] = {"fact": "till_sales", "agg": "count", "where": "next_brought > sale_id"}
RAW["measures"]["later_steps"] = {"fact": "events", "agg": "count", "where": "nth_step > 1 AND step_before = 'view'"}
# a counter read on some of a customer's events, often below the reading before
RAW["facts"]["events"]["counters"] = {"climbed": {"of": "CASE WHEN event_type <> 'cart' THEN event_id % 40 END", "reset": "restart"}, "strict": {"of": "event_id % 90 + 0.5", "reset": "refuse"}}
RAW["measures"] |= {"climb": {"fact": "events", "agg": "sum", "expr": "climbed"}, "climb_strict": {"fact": "events", "agg": "sum", "expr": "strict", "where": "event_type <> 'view'"},
                    "level_now": {"fact": "events", "agg": "sum", "expr": "CASE WHEN event_type <> 'cart' THEN event_id % 40 END", "read": "closing"}}
RAW["timezone"] = "America/New_York"
RAW["entity"]["steps"]["life_classic"] = [0, 6, 29]       # days 0, 6 and 29 only: a day in no bracket is left out
RAW["facts"]["tickets"]["observed_from"] = "2025-12-28"    # known before the first ticket (1 January): 0 there, not empty
DIFF_MODEL = build(RAW)
REF_MODEL = with_roles(DIFF_MODEL)          # the reference reads a dimension through another role of its table (role__dimension) itself
# The same model with facts that load later than as_of may say (their `watermark`): orders known up to 25 days before
# their latest row (14 April; the rows after it are in the table and not read) and subscriptions up to 70 days before
# theirs (15 April); spend, events, the customers, tickets and the wallet up to their latest row (10 May, 11 April, 18
# April, 10 April, 31 March). Every rule reads the earlier of as_of and that day (SEMANTICS 2).
MARKS = {"orders": "max(order_date) - INTERVAL 25 DAY", "subscriptions": "max(started_on) - INTERVAL 70 DAY", "spend": True, "events": True,
         "customers": True, "tickets": True, "wallet": True, "price_tags": "max(seen_at) - INTERVAL 45 DAY"}
MARKED_RAW = copy.deepcopy(RAW)
for fact, mark in MARKS.items():
    MARKED_RAW["facts"][fact]["watermark"] = mark
MARKED_MODEL = build(MARKED_RAW)
MARKED_REF = with_roles(MARKED_MODEL)
# Facts whose periods without a row were not loaded (`gaps: empty`): the days no order or customer has, those before the data
GAPS_RAW = copy.deepcopy(RAW)
for fact in ("orders", "customers", "spend"):
    GAPS_RAW["facts"][fact]["gaps"] = "empty"
GAPS_RAW["facts"]["spend"]["grain"] = "month"            # ... and spend known by whole months
GAPS_MODEL = build(GAPS_RAW)
GAPS_REF = with_roles(GAPS_MODEL)
MIN_GROUP_MODEL = build({**RAW, "min_group": "buyers >= 20"})    # the rows of small groups merged into the row is_other
MIN_GROUP_REF = with_roles(MIN_GROUP_MODEL)


def _refused(ref: str) -> bool:
    from reference import Resolver
    try:
        Resolver(DIFF_MODEL).ref(ref)
    except Refused:
        return True
    return False

FILTERS = ["paid", "acq_paid", "de", "eu", "completed", "big", "repeat_d7", "big_spender", "two_paid", "cheap_d30", "eur", "usd_big", "aov_band", "was_big", "median_low", "toys", "gift_or_paid", "vip", "not_vip", "lapsed", "came_paid", "spender_big",
           "low_wallet", "b2b_or_low",
           "period_busy"]
LIVES = ["D1", "D3", "D7", "D30", "D14", "DAY0", "DAY1", "DAY6", "life(1, 3)", "life(7, 13)", "life(0, 2)", "life(4, 4)",
         "DAY2+", "DAY29+", "DAY0+", "life(-7, -1)", "life(-3, 2)", "life(-1, -1)"]    # days below 0: before the anchor day
WINDOWS = ["last(7, day)", "last(1, month)", "last(2, week)", "last(1, quarter)", "to_date(month)", "to_date(week)", "to_date(year)", "to_date",
           "last(1, fiscal_quarter)", "to_date(fiscal_year)", "last(2, retail_week)", "to_date(retail_month)", "to_date(retail_quarter)"]   # the model's calendar
SCOPES = ["total", "total(country)", "total(month)", "total(channel, cohort_month)", "total(acq_channel)", "ignore(country)", "ignore(channel, amount)",
          "total(life_week)", "total(stage_month)", "total(lifecycle_week)", "by(country)", "by(month, channel)", "by(cohort_month, acq_channel)", "by(status)",
          "ignore(period)", "ignore(period, country)", "total(category)", "ignore(segment)", "total(acq_campaigns__channel)", "ignore(account_week)"]
SHIFTS = ["shift(-1, month)", "shift(1, week)", "shift(-2, day)", "shift(-1, quarter)", "shift(-1, fiscal_quarter)", "shift(1, retail_week)",
          "shift(-1, retail_year)", "shift(1, retail_year)", "shift(-1, period)",   # period: refused without one
          "parallel(-1, month)", "parallel(1, week)", "parallel(-1, fiscal_quarter)"]   # whole periods: refused by a finer key
CUTS = ["before(2026-02-15)", "after(2026-03-01)", "after(2026-01-20)", "after(last 2 months)", "before(this month)", "after(last 45 days)"]   # relative: from as_of
ANCHORS = ["anchor(signup)", "anchor(first_order)", "anchor(signup)"]   # lives from another anchor (or the one in use)
TRIMS = ["no_top_loyal", "loyal_capped", "no_top1", "no_whales", "core", "no_frequent", "no_top50", "capped", "orders_capped", "no_top_usd", "no_top_mrr", "days_capped",
         "big_visits_out", "agency_capped", "top_country_out", "known_no_whales"]
BY = ["acq_up", "month", "week", "quarter", "year", "day", "cohort_month", "cohort_week", "channel", "acq_channel", "country", "status",
      "life_week", "orders_d7", "paid_orders_d7", "stage_month", "stage_week", "lifecycle_month", "lifecycle_week", "visit_orders", "visit_refunds", "session_carts", "plan", "plan_then", "wallet_then", "currency",
      "loyal_band", "loyal_third", "aov_each", "amount_band", "customer_aov", "visit_aov", "aov_de", "orders_acq", "kept_orders", "agency", "acq_agency", "tier_then", "category", "department", "segment",
      "acq_campaigns__channel", "acq_agencies__agency", "campaigns__acq_channel", "orders_not_vip", "days_held",   # role__dimension: through another role of its table
      "account_week", "account_hour", "account_day",     # a second time axis of the entity
      "fiscal_quarter", "fiscal_year", "retail_week", "retail_month", "retail_quarter", "cohort_fiscal_quarter", "cohort_retail_month",
      "stage_retail_month",                             # periods of the model's calendar
      "period_orders", "period_aov", "q1_paid", "around_orders", "period_country_buyers", "spent_bins", "order_pairs", "signup_d7", "spent_group", "busy_group", "aov_group", "visit_group", "came_group", "peers_paid", "peers_aov", "kept_group",
      "tz_hour", "first_channel", "last_status", "first_plan", "last_event_tz", "same_channel", "spender", "spender_country", "late", "tip_band", "channel_or",
      "day_of_week", "hour_of_day", "day_of_month", "month_of_year",     # parts of the date a calendar key reads
      "hour",                                           # a key of the clock (more of them, by minutes too: test_hours_differential.py)
      "bought_ever",                                    # a column of a table given by SQL
      "log", "done_first",                              # the part of a union a row is of; the first of a customer's rows of both parts
      "opened_by", "last_done", "closed_with", "visit_steps", "sitting_steps", "terms_of", "last_plan",          # columns of a table of groups: of the row's visit, or of the visit itself
      "step_before", "nth_step", "place_before", "last_buy", "cart_before", "paid_before", "nth_paid",        # read off the customer's events around the row
      "price_then"]                                     # a state of a fact of changes the engine derives, per product
LIFE = ["life_day", "life_week", "life_month", "life_quarter", "life_calendar_month", "life_calendar_quarter", "life_fortnight", "life_bracket", "life_classic"]
VALUES = {"channel": ["paid", "organic", "none"], "acq_channel": ["paid", "organic"], "country": ["DE", "FR", "US", "XX", "de", "Ål"],
          "status": ["completed", "refunded"], "amount": [40.0, 80.0, 120.0], "orders_d7": [1, 2, 5], "spent": [0.0],
          "visit_orders": [0, 1, 2], "visit_refunds": [0, 1], "session_carts": [0, 2], "plan": ["basic", "legacy"], "plan_then": ["pro", "legacy"], "price_then": [10, 41.5],
          "opened_by": ["view", "cart"], "last_done": ["purchase"], "closed_with": ["view"], "log": ["seen"], "bought_ever": [1, 2], "done_first": ["view", "completed"], "visit_steps": [1, 3], "sitting_steps": [1, 2], "terms_of": [1, 2], "last_plan": ["pro", "legacy"], "step_before": ["view", "cart"], "nth_step": [1, 2, 5], "place_before": [1, 3], "last_buy": [1, 3], "cart_before": [1, 2], "paid_before": ["view"], "nth_paid": [1, 2], "wallet_then": ["high"], "currency": ["EUR", "GBP"], "aov_each": [0, 40, 120.5], "amount_band": [40, 120.5], "visit_aov": [100],
          "agency": ["Bluefin"], "acq_agency": ["Northwind", "Idle"], "tier_then": ["entry"], "category": ["toys", "gifts"], "department": ["kids"],
          "segment": ["vip", "b2b"], "acq_campaigns__channel": ["paid"], "acq_agencies__agency": ["Northwind"],
          "period_orders": [0, 1, 2], "q1_paid": [0, 2], "order_pairs": [0, 2, 4], "signup_d7": [0, 1], "spent_bins": [100.0005, 350.0005], "spent_group": [1, 4], "busy_group": [1, 3], "aov_group": [2, 3], "visit_group": [1], "came_group": [1, 3],
          "account_week": [-3, -1, 0, 5], "account_day": [-1, 0, 30], "account_hour": [-1, 0, 400],     # keys of an axis: filters only
          "first_channel": ["paid", "organic"], "last_status": ["completed"], "first_plan": ["basic", "legacy"], "last_event_tz": ["cart", "view"],
          "same_channel": ["same", "other"], "spender": ["big", "paid", "came paid"], "spender_country": ["big/DE", "other/?"], "late": ["early", "completed"], "tip_band": ["high", "low"], "channel_or": ["paid", "none"],
          "day_of_week": [1, 6, 7], "hour_of_day": [0, 9, 20], "day_of_month": [1, 15, 31], "month_of_year": [1, 2, 4],
          "month": ["2026-01", "2026-03-01", "last month"], "quarter": ["2026-Q1", "2026-04-01"], "week": ["2026-01-05", "2026-03-30"]}   # parts of a date
PERIODS = ["month", "quarter", "week"]                                  # calendar keys: filters only here (`by` has them)
AXES = ["account_week", "account_day", "account_hour"]
PARTS = ["day_of_week", "hour_of_day", "day_of_month", "month_of_year"]
RANGES = {"country": ["DE", "FR", "US", None], "amount": [0, 50, 99.5, 150, None], "orders_d7": [0, 2, 4, None], "spent": [0, 500, 2000, None],
          "aov_each": [0, 40, 300, None], "visit_steps": [1, 2, 4, None], "sitting_steps": [1, 2, 3, None], "terms_of": [1, 2, 3, None], "nth_step": [1, 2, 4, None], "period_orders": [0, 1, 3, None], "around_orders": [0, 2, 5, None], "period_aov": [0, 45.0005, 90.0005, None],
          "account_week": [-4, -1, 0, 3, 7, None], "account_day": [-20, 0, 15, 60, None], "account_hour": [-500, -1, 0, 400, 2000, None],
          "day_of_week": [1, 3, 6, 7, None], "hour_of_day": [0, 8, 12, 23, None], "day_of_month": [1, 10, 28, None], "month_of_year": [1, 3, 12, None]}
ZONES = ["Europe/Berlin", "Asia/Kolkata", "UTC", "Pacific/Auckland", "America/New_York"]   # a request's zone: half hours, the south, the model's own
START, DAYS = dt.date(2026, 1, 1), 150
SAMPLES = [0.5, 0.25, 0.7, 1]             # fractions of the customers read (1: every row, still in the shape of a sample)


def case(req: dict):
    """A request the test always checks (one found failing once)."""
    def add(test):
        if not hasattr(test, "cases"):
            test.cases = []
        test.cases.insert(0, req)      # in place: above @sharded too, its test reads the same list
        return test
    return add


def drawn_by() -> tuple:
    """The choices Hypothesis draws the running request by; none for one written out."""
    data = current_build_context().data
    return () if data is None else tuple(data.choices)


def sharded(strategy):
    """The test over requests drawn from `strategy`, in parts (drawn_parts.parts, parametrized by
    `shard`: xdist spreads them over workers). Each part draws its own requests; with --hypothesis-seed, each its own
    seed made from it. The @case requests are dealt out to the parts, each checked once."""
    def wrap(body):
        cases = getattr(body, "cases", [])
        shards = parts(EXAMPLES, len(cases))

        @pytest.mark.parametrize("shard", range(shards))
        def test(dirty, dirty_backend, data, shard):
            passed: dict[str, tuple] = {}      # a request that passed -> the choices it was drawn by

            def run(dirty, dirty_backend, data, req):
                asked = json.dumps(req, sort_keys=True, default=str)
                # Hypothesis draws near copies: 41 of 150 requests were ones it had drawn before (22 Dec 2026); another instead. The
                # same choices run again are a replay of its own, which must end as it did ("Inconsistent results", 23 Dec)
                if passed.get(asked, drawn_by()) != drawn_by():
                    reject()
                data.bound()       # the module's Data, shared by thousands of requests: its copies per as_of kept bounded
                body(dirty, dirty_backend, data, req)
                passed.setdefault(asked, drawn_by())
            run_part(run, body.__name__, strategy(), cases, EXAMPLES, shard, shards, dirty, dirty_backend, data)
        test.__name__, test.__qualname__, test.__doc__ = body.__name__, body.__qualname__, body.__doc__
        test.cases = cases          # an @case above @sharded adds to the same list: none is left out
        return test
    return wrap


ROUNDED = sorted(n for n, x in DIFF_MODEL.measures.items() if x.places is not None)       # apart: what splits a difference reads them as computed
DRAWN = sorted(set(DIFF_MODEL.measures) - {"last_order_day", *ROUNDED})     # a date (the last order's), read by a dimension only: not a number to add up


NAMED_SHIFTS = ["(-1, month)", "(1, week)", "(-1, day)", "(1, day)", "(-1, quarter)", "(-1, period)", "(-1, fiscal_quarter)"]


SHARE_OF = ["country", "month", "channel", "acq_channel", "cohort_month", "life_week", "country, month"]     # share(d): the part of the row in the total over d


@st.composite
def any_references(draw):
    name = draw(st.sampled_from(ROUNDED if draw(st.integers(0, 11)) == 0 else DRAWN))
    ordinary = FILTERS + LIVES + TRIMS + SHIFTS + SCOPES + WINDOWS + CUTS + ANCHORS
    style = draw(st.sampled_from(["plain", "plain", "share", "compare"]))
    mods = draw(st.lists(st.sampled_from(ordinary), max_size=3))
    if style == "plain":
        return "@".join([name, *mods])
    if style == "share":                       # share(X) naming one ordinary modifier, or dimensions, anywhere among the others
        named = [m for m in ordinary if not m.startswith(("total", "by("))]       # share(total(d)), share(by(d)) are refused
        arg = draw(st.sampled_from([*named, *SHARE_OF * (len(named) // len(SHARE_OF))]))     # half and half
        mods.insert(draw(st.integers(0, len(mods))), f"share({arg})")
    else:                                      # delta(n, unit) / relative_change(n, unit), anywhere among the others
        kind = draw(st.sampled_from(["delta", "relative_change"]))
        args = draw(st.sampled_from(NAMED_SHIFTS))
        mods.insert(draw(st.integers(0, len(mods))), f"{kind}{args}")
    return "@".join([name, *mods])


def means(ref: str) -> bool:
    """Whether the reference reads the measure at all, whatever the request (two windows, a trim of a funnel's step: it does not)."""
    try:
        Resolver(REF_MODEL).ref(ref)
    except Refused:
        return False
    return True


@st.composite
def references(draw):
    """A drawn measure without the modifiers that leave it no meaning, the last first; one in eight as it was drawn, for
    the refusals. Half of the requests were refused for one measure of theirs, and compared no number."""
    ref = draw(any_references())
    if draw(st.integers(0, 7)) == 0:
        return ref
    name, *mods = ref.split("@")
    while mods and not means("@".join([name, *mods])):
        fewer = [mods[:j] + mods[j + 1:] for j in reversed(range(len(mods)))]
        mods = next((m for m in fewer if means("@".join([name, *m]))), fewer[0])
    return "@".join([name, *mods])


RELATIVE = ["last 7 days", "last day", "last 2 weeks", "last week", "last month", "last 2 months", "last quarter", "this week",
            "this month", "this quarter", "this year", "last year", "last 30 days",
            "last fiscal_quarter", "this fiscal year", "last 2 retail weeks", "this retail_month", "last retail_quarter", "this retail_year"]


def span(draw):
    if draw(st.integers(0, 3)) == 0:
        return draw(st.sampled_from(RELATIVE))
    a, b = sorted(draw(st.lists(st.integers(0, DAYS), min_size=2, max_size=2)))
    return [str(START + dt.timedelta(days=a)), str(START + dt.timedelta(days=b))]


BRIDGED = {"category", "department", "segment"}       # several values per row: `every` value passes, or one of them


def allowed(draw, d):
    """A filter: a list of values, or a mapping of `in`, `not`, `between`, `gt`, `lt`, `gte`, `lte`, a part of a text (maybe whatever the case), `empty`; through a
    bridge, maybe with `every`."""
    values = lambda: draw(st.lists(st.sampled_from(VALUES[d]), min_size=1, max_size=2, unique=True))
    kind = draw(st.sampled_from(["list", "list", "not", "between", "empty", "not+empty", "gt", "lt", "gte", "starts", "ends", "contains",
                                 *(["every not", "every in"] if d in BRIDGED else [])]))
    if d in PERIODS and kind in ("starts", "ends", "contains", "gt", "lt", "gte", "between"):     # no text of a period; a bound is one period, not "last month"
        v = draw(st.sampled_from([x for x in VALUES[d] if not x.startswith("last")]))
        return {"not": [v]} if kind in ("starts", "ends", "contains") else {"between": [v, None]} if kind == "between" else {kind: v}
    if kind.startswith("every"):
        return {kind[6:]: values(), "every": True}
    if kind == "list":
        return values()
    if kind == "not":
        return {"not": values()}
    if kind == "not+empty":
        return {"not": values(), "empty": False}
    if kind == "empty":
        return {"empty": draw(st.booleans())}
    if kind in ("starts", "ends", "contains"):          # a text's first, last or inner letters (or the whole of it), as written or whatever the case
        texts = [v for v in VALUES[d] if isinstance(v, str)]
        if not texts:
            return {"in": values()}
        t = draw(st.sampled_from(texts))
        n = draw(st.integers(1, len(t)))
        word, part = {"starts": ("starts_with", t[:n]), "ends": ("ends_with", t[-n:]), "contains": ("contains", t[len(t) // 3:][:n])}[kind]
        return {word: part.swapcase(), "case_sensitive": False} if draw(st.booleans()) else {word: part}
    if d not in RANGES:
        return {"in": values()}
    if kind in ("gt", "lt", "gte"):         # strictly above or below a value the data has or not
        return {kind: draw(st.sampled_from([v for v in RANGES[d] if v is not None]))}
    lo, hi = draw(st.sampled_from(RANGES[d])), draw(st.sampled_from(RANGES[d]))
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    return {"between": [lo, hi]}


def joined(draw, depth: int = 0):
    """A condition of `filters`: a mapping of dimensions (all must hold), or `or` / `and` of such conditions, nested once."""
    if depth < 2 and draw(st.integers(0, 2)):
        join = draw(st.sampled_from(["or", "or", "and"]))
        return {join: [joined(draw, depth + 1) for _ in range(draw(st.integers(1, 3)))]}
    dims = draw(st.lists(st.sampled_from(sorted(set(VALUES) - set(AXES) - set(PARTS))), min_size=1, max_size=2, unique=True))
    return {d: allowed(draw, d) for d in dims}


@st.composite
def requests(draw):
    req = {"measures": draw(st.lists(references(), min_size=1, max_size=4, unique=True)),
           "by": draw(st.lists(st.sampled_from(BY), max_size=2, unique=True)),
           "as_of": str(START + dt.timedelta(days=draw(st.integers(10, DAYS))))}
    whole = next((u for m in req["measures"] for u in PARALLEL_KEYS if re.search(rf"parallel\(-?\d+, {u}\)", m)), None)
    if whole and draw(st.integers(0, 5)) != 2:    # whole periods are refused by a finer key, a step of life, a cohort: nearly every one was
        req["by"] = draw(st.lists(st.sampled_from(PARALLEL_KEYS[whole]), max_size=2, unique=True))
    if draw(st.booleans()):
        req["period"] = span(draw)
    if draw(st.integers(0, 3)) == 0:
        req["cohort"] = span(draw)
    if draw(st.integers(0, 3)) == 0:         # the day every life starts: sign-up, or the default named
        req["anchor"] = draw(st.sampled_from(["signup", "signup", "first_order"]))
    if draw(st.integers(0, 3)) == 0:
        dims = draw(st.lists(st.sampled_from(sorted(VALUES)), min_size=1, max_size=2, unique=True))
        req["filters"] = {d: allowed(draw, d) for d in dims}
    if draw(st.integers(0, 4)) == 0:
        c = joined(draw)
        req["filters"] = {**req.get("filters", {}), **(c if set(c) <= {"or", "and"} else {"and": [c]})}
        event(f"every under or, and: {chr(39) + 'every' + chr(39) in str(c)}")
    if draw(st.integers(0, 7)) == 0:         # the request's zone over the model's New York: the days and hours of events_tz move
        req["timezone"] = draw(st.sampled_from(ZONES))
    if draw(st.integers(0, 5)) == 0:         # a sample of the customers: sums and counts scaled back, with intervals
        req["sample"] = draw(st.sampled_from(SAMPLES))
    if req["by"] and draw(st.integers(0, 4)) == 0:
        req["totals"] = draw(st.sampled_from([True, True, "shown"]))       # `shown`: with the `limit` or the `having` drawn below
    if req["by"] and draw(st.integers(0, 4)) == 0:
        req["fill"] = False
    noise = False
    if draw(st.integers(0, 3)) == 0:
        a, b = draw(references()), draw(references())
        shape = draw(st.sampled_from(["{a} / nullif({b}, 0)", "{a} - {b}", "coalesce({a}, 0) + 2.5", "greatest({a}, {b})",
                                      "CASE WHEN round({a}, 9) > round({b}, 9) THEN 1 ELSE 0 END", "round({a} / 9.7, 5)",
                                      "round({a}, 9) > round({b}, 9)", "round({a}, 9) BETWEEN 20.5 AND round({b}, 9)",   # flags
                                      # outside its domain empty; rounded first: a difference of 0 or -1e-16 decides the domain
                                      "sqrt(round({a} - {b}, 9))", "ln(round({a} - {b}, 9))", "power(round({a} - {b}, 9), 0.5)",
                                      "power(round({a} - {b}, 9), -1)", "CASE WHEN round({a}, 9) > round({b}, 9) THEN 'up' ELSE 'down' END"]))
        # no exact half at the 5th place: amounts in cents over a count of rows often end in ...125, and times 3 they sit
        # on a tie (311.484375), where how a float's half is rounded is the database's own (and the last bit's); over 97
        # they cannot, short of 32 rows and a sum a multiple of 97. Two sums of the same amounts added in another order
        # (891.72 and 891.7199999999999) are one number, not a > b: rounded first.
        if draw(st.integers(0, 3)) != 1:    # over the rows of the answer, some 60 shapes (each sets `by`); rank of counts only (a float tie is no tie)
            a = draw(st.sampled_from(["orders", "new_customers", "buyers"])) + "".join(f"@{m}" for m in draw(st.lists(st.sampled_from(FILTERS), max_size=1)))
            b = draw(st.sampled_from(["orders", "new_customers", "buyers"])) + "".join(f"@{m}" for m in draw(st.lists(st.sampled_from(FILTERS), max_size=1)))
            shape = draw(st.sampled_from(["running({a})", "{a} / nullif(first({a}), 0)", "rank({a})", "payback({a}, {b})",
                                          "{a} - previous({a})", "next({a})", "rank({a}, {k})", "rank(-{a}, {k})",
                                          "running({a}, {k})", "first({a}, {k})", "previous({a}, 2)", "next({a}, 2, {k})",
                                          "rank({a}, {k}, all_levels)", "rank(-{a}, all_levels)", "rank({a}, all)", "rank(-{a}, all)",
                                          "average({a})", "average({a}@D7, {b}@D7)", "complete({a}@D30)", "{a}@D7 - average({a}@D7, new_customers@D7)",
                                          "forecast({a}, 2, linear)", "forecast({a}, 3, moving, 2)", "forecast({a}, 2, smooth, 0.4) - {b}",
                                          "forecast({a}, 3, holt, 0.5, 0.2)", "forecast_low({a}, 2, linear, 0.9)", "forecast_high({a}, 1, linear)",
                                          "zscore({a}, 3)", "zscore({a}, 4, mad)", "anomaly({a}, 3, 1.7)", "anomaly({a}, 5, 2.3, mad)",
                                          "anomaly({a}, 4, 1.5, above)", "anomaly({a}, 3, 1.2, mad, below)", "expected({a}, 3)",
                                          "expected_high({a}, 3, 1.2) - {a}", "expected_low({a}, 4, 2, mad)",
                                          "survival({a})", "survival({a}, new_customers)", "projected({a})", "projected({a}) - {a}",
                                          "survival_low({a})", "survival_high({a}, new_customers, 0.9)", "projected_high({a}) - {a}", "projected_low({a}, 0.8)",
                                          "shrunk(orders@refunded, orders)", "shrunk(orders@refunded, orders, {k})",
                                          "streak({a} > {b})", "streak({a} >= 2) - streak({a} < 2)", "current_streak({a} >= {b})", "streak({a} >= previous({a}))",
                                          "forecast({a}, 3, winters, 0.3, 0.1, 0.2)", "forecast({a}, 2, winters_mul, 0.4, 0.2, 0.1)",
                                          "forecast({a}, 2, smooth, auto)", "forecast({a}, 3, holt, auto)", "forecast_low({a}, 2, smooth, 0.4)",
                                          "forecast_high({a}, 3, holt, 0.5, 0.2, 0.9)", "forecast_low({a}, 2, winters, 0.3, 0.1, 0.2)",
                                          "forecast({a}, 2, naive)", "forecast_high({a}, 3, drift)", "forecast_low({a}, 2, snaive, 0.9)",
                                          "forecast({a}, 3, linear_season)", "forecast_high({a}, 2, log_linear)", "forecast({a}, 3, theta, 0.4)",
                                          "forecast_low({a}, 2, theta, auto)", "forecast({a}, 3, croston, 0.2)", "forecast({a}, 2, croston_sba, 0.1) - {b}",
                                          "forecast({a}, 3, damped, 0.5, 0.2, 0.9)", "forecast_high({a}, 2, damped, auto)",
                                          "backtest_mase({a}, 2, naive)", "backtest_mae({a}, 3, holt, 0.5, 0.2)", "backtest_mape({a}, 2, drift)",
                                          "backtest_mase({a}, 2, smooth, auto) - backtest_mase({a}, 2, theta, 0.3)",
                                          "forecast({a}, 2, auto)", "forecast_high({a}, 3, auto, 0.9) - {b}",
                                          "forecast({a}, 3, croston, auto)", "forecast({a}, 2, croston_sba, auto) - {b}",
                                          "backtest_mae({a}, 2, drift, folds, 3)", "backtest_mase({a}, 1, smooth, auto, folds, 2)",
                                          "forecast({a}, 2, auto, smoothing)", "forecast_low({a}, 2, auto, smoothing, 0.8)",
                                          "forecast({a}, 3, snaive, season, auto)", "forecast_high({a}, 2, linear_season, season, auto)",
                                          "forecast({a}, 2, winters, 0.4, 0.2, 0.3, season, auto)", "forecast_low({a}, 2, winters, 0.3, 0.1, 0.2, season, auto, 0.9)",
                                          "backtest_mae({a}, 1, winters, auto, season, auto)",
                                          "forecast_high({a}, 2, winters_mul, 0.3, 0.1, 0.2)", "forecast_low({a}, 3, winters_mul, 0.4, 0.2, 0.1, season, auto, 0.8)"]))
            if "forecast" in shape or "backtest" in shape:              # along a date of the rows (a cohort's: refused by both), fitted on a period
                req["by"] = [draw(st.sampled_from(["month", "week", "day", "fiscal_quarter", "cohort_month"])), *req["by"][:1]]
                if draw(st.integers(0, 5)):
                    req["period"] = req.get("period") or span(draw)
                    req.pop("fill", None)
            elif "survival" in shape or "projected" in shape:      # along a step of life over the cohorts of a cohort key, maybe per a category
                req["by"] = [draw(st.sampled_from(["cohort_month", "cohort_week", "cohort_retail_month"])),
                             draw(st.sampled_from(["life_week", "life_month", "life_calendar_month", "life_bracket", "life_fortnight"])),
                             *draw(st.lists(st.sampled_from(["country", "acq_channel", "channel"]), max_size=1))]
                if draw(st.booleans()):
                    req["by"].reverse()
            elif "rank" not in shape:
                req["by"] = [draw(st.sampled_from(["month", "week", "cohort_month", "life_week"])), *req["by"][:1]]
                if draw(st.booleans()):          # the key to go along anywhere in `by`: a step of life after a cohort or a category
                    req["by"].reverse()
            else:                                # rows to rank: a category, with or without a date to rank within
                req["by"] = [draw(st.sampled_from(["country", "channel", "acq_channel"])), *draw(st.lists(st.sampled_from(["month", "week"]), max_size=1))]
            req["by"] = list(dict.fromkeys(req["by"]))
            if "{k}" in shape:                   # a key of `by` to rank within, or to restart on (not the one it goes along)
                along = "life_week" if "life_week" in req["by"] else next((d for d in req["by"] if d in ("month", "week", "cohort_month")), None)
                keys = req["by"] if "rank" in shape else [d for d in req["by"] if d != along]
                shape = shape.replace("{k}", draw(st.sampled_from(keys))) if keys else shape.replace(", {k}", "")
        noise = shape == "{a} - {b}"
        if "'up'" in shape:         # a label has no interval
            req.pop("sample", None)
        req["formulas"] = {"f1": shape.format(a=a, b=b)}
        req["measures"].append(draw(st.sampled_from(["f1", "f1", *(f"f1@{m}" for m in FILTERS)])))
    if draw(st.integers(0, 4)) == 0:
        pool = [*req["measures"], *([draw(references())] if draw(st.integers(0, 3)) == 0 else [])]   # also a measure the answer does not show
        names = draw(st.lists(st.sampled_from(pool), min_size=1, max_size=2, unique=True))
        f1 = req.get("formulas", {}).get("f1", "")
        flag = (not f1.startswith("CASE") and any(w in f1 for w in (" > round", " BETWEEN "))) or f1.startswith(("complete(", "anomaly("))   # a comparison, not a number made of one
        words = [["up"], {"not": ["down"]}, {"empty": True}]
        req["having"] = {n: draw(st.sampled_from(words)) if "'up'" in f1 and n.split("@")[0] == "f1"
                         else draw(st.sampled_from([True, False, {"not": [True]}, {"empty": True}])) if flag and n.split("@")[0] == "f1"
                         else payback_condition(draw) if f1.startswith("payback(") and n.split("@")[0] == "f1" else condition(draw, not (noise and n.split("@")[0] == "f1" or "@delta" in n or "@relative_change" in n))
                         for n in names}
    if req["by"] and len(req["by"]) < 3 and draw(st.integers(0, 4)) == 0:     # subtotals: of the first dimension, of the second, or of every level
        req["by"] = list(dict.fromkeys([*req["by"], *draw(st.lists(st.sampled_from(BY), min_size=1, max_size=3 - len(req["by"])))]))
        if len(req["by"]) > 1:      # ... or over subsets of `by`: every one (a cube), or the keys after the first
            req["subtotals"] = draw(st.sampled_from([True, req["by"][:1], req["by"][1:2]] if len(req["by"]) > 2 else [True, req["by"][:1]]))
            if draw(st.integers(0, 2)) == 0:
                req["subtotals"] = draw(st.sampled_from(["cube", [req["by"][1:]]]))
    if draw(st.integers(0, 4)) == 0:          # the order of the rows: by a requested measure or key (alone: descending)
        column = draw(st.sampled_from([*req["measures"], *req["by"]]))
        req["sort"] = column if draw(st.integers(0, 3)) == 0 else [column, draw(st.sampled_from(["asc", "desc"]))]
        others = [c for c in dict.fromkeys([*req["measures"], *req["by"]]) if c != column]
        if others and draw(st.integers(0, 2)) == 0:          # ... then by another one
            req["sort"] = [[column, draw(st.sampled_from(["asc", "desc"]))], [draw(st.sampled_from(others)), draw(st.sampled_from(["asc", "desc"]))]]
    if draw(st.integers(0, 4)) == 0:          # the first rows only: with subtotals, the rows of the breakdown counted
        req["limit"] = draw(st.integers(1, 6))
    if draw(st.integers(0, 12)) == 0:         # the model's guards off
        req["guards"] = False
    return req


def without_formula(req: dict) -> dict:
    """The request without the formula drawn with it: `by` is drawn again, and most formulas over the rows go along a key they were
    drawn with (a third of the cohort triangles was refused for a survival curve without its cohort, 22 Dec 2026)."""
    if req.pop("formulas", None):
        req["measures"] = [m for m in req["measures"] if m.split("@")[0] != "f1"]
        if having := {n: c for n, c in (req.pop("having", None) or {}).items() if n.split("@")[0] != "f1"}:
            req["having"] = having
    return req


PARALLEL_KEYS = {"month": ["month", "quarter", "country", "channel"], "week": ["week", "country", "acq_channel"],    # no key finer than its unit
                 "fiscal_quarter": ["fiscal_quarter", "fiscal_year", "country"]}


def sort_kept(req: dict) -> dict:
    """The request with `sort` left out when the strategy drew its measures or keys again and the column is gone."""
    sort = req.get("sort")
    if sort is not None and any(c not in [*req["measures"], *req["by"]] for c, _ in sort_items(sort)):
        req.pop("sort")
    return req


# thresholds no value of a measure can equal (counts are whole, money has cents): a float on either side of a boundary
# would tell the engine from the reference by rounding, not by meaning
LIMITS = [0.2505, 0.5, 2.5, 20.5, 100.0005, 1000.0005, 50000.0005]


def condition(draw, zero=True):
    """`having` on a measure's value: between, empty, or not zero. Without `zero`, never against zero: the difference
    of two fractions that are one number (an average and a median of two amounts) is 0 or 1.4e-14 by the order a
    database added them in, on DuckDB from run to run, and a comparison with 0 would tell the last bit, not the meaning.
    So is a change (`@delta`, `@relative_change`) of a value that stayed the same: 0 or -1.1e-16."""
    kind = draw(st.sampled_from(["between", "between", "empty", "not", "gt", "lt"]))
    if kind == "empty" or (kind == "not" and not zero):
        return {"empty": draw(st.booleans())}
    if kind == "not":
        return {"not": [0]}
    if kind in ("gt", "lt"):
        return {kind: draw(st.sampled_from(LIMITS))}
    lo, hi = sorted(draw(st.lists(st.sampled_from(LIMITS), min_size=2, max_size=2)))
    return {"between": draw(st.sampled_from([[lo, hi], [lo, None], [None, hi]]))}


# days a payback along a date or a cohort is compared with (the first day of a month or a week, and days inside them)
PAYBACK_DAYS = ["2026-01-01", "2026-01-05", "2026-01-20", "2026-02-01", "2026-02-16", "2026-03-01", "2026-04-01"]


def payback_condition(draw):
    """`having` on a payback: steps (numbers), days (YYYY-MM-DD) or empty; the kind that does not fit `by` is refused by both."""
    kind = draw(st.sampled_from(["steps", "days", "days", "empty"]))
    if kind == "empty":
        return {"empty": draw(st.booleans())}
    values = [0, 1, 2, 4, 1.5] if kind == "steps" else PAYBACK_DAYS
    op = draw(st.sampled_from(["between", "lt", "gt", "in", "not"]))
    if op in ("lt", "gt"):
        return {op: draw(st.sampled_from(values))}
    if op in ("in", "not"):
        return {op: draw(st.lists(st.sampled_from(values), min_size=1, max_size=2, unique=True))}
    lo, hi = sorted(draw(st.lists(st.sampled_from(values), min_size=2, max_size=2)))
    return {"between": draw(st.sampled_from([[lo, hi], [lo, None], [None, hi]]))}


# Rows that real data has and the clean shop has not: they exercise empty values and rows outside every cohort.
DIRT = """
INSERT INTO orders VALUES (90001, 9001, 2, DATE '2026-02-03', 120.0, 'completed', 2.5, 'EUR', NULL),  -- a customer the table does not know
                          (90002, 9001, 4, DATE '2026-03-10', 80.0, 'completed', NULL, NULL, NULL),  -- no currency
                          (90003, 5, NULL, DATE '2026-02-11', 40.0, 'completed', NULL, 'JPY', NULL), -- no campaign, a currency the table does not know
                          (90004, 6, 99, DATE '2026-02-12', 55.0, NULL, 1.0, 'USD', NULL),          -- a campaign the table does not know, no status
                          (90005, 7, 1, DATE '2026-03-01', NULL, 'completed', NULL, 'EUR', NULL);    -- no amount
UPDATE fx_rates SET usd_per_unit = NULL WHERE currency = 'EUR' AND day = (SELECT min(day) FROM fx_rates WHERE day >= DATE '2026-02-10');
UPDATE customers SET first_order_date = first_order_date + 4 WHERE customer_id % 9 = 0; -- orders before the anchor
UPDATE customers SET country = NULL WHERE customer_id % 17 = 0;
-- countries whose order by bytes (every test database's, as DuckDB's) differs from a language's: 'de' after 'XX', not
-- next to 'DE' (or equal to it, case aside); 'Ål' after 'de', not before 'DE'. A database that sorts or compares text
-- otherwise answers `between`, `gt` and `lt` on them otherwise: the test fails rather than pass by the data's luck
UPDATE customers SET country = 'de' WHERE customer_id % 29 = 1;
UPDATE customers SET country = 'Ål' WHERE customer_id % 29 = 2;
UPDATE customers SET acq_campaign_id = NULL WHERE customer_id % 23 = 0;
INSERT INTO customers VALUES (9002, NULL, 1, 'DE', DATE '2026-02-01', TIMESTAMP '2026-02-01 08:00:00');  -- signed up, no first order: one anchor only
INSERT INTO orders VALUES (90006, 9002, 1, DATE '2026-02-20', 60.0, 'completed', NULL, 'GBP', NULL);
INSERT INTO ad_spend VALUES (77, DATE '2026-02-02', 500);                                -- spend of an unknown campaign
INSERT INTO customers VALUES (9003, DATE '2026-02-05', 2, 'FR', NULL, NULL);             -- a customer whose only order has no amount
INSERT INTO orders VALUES (90007, 9003, 2, DATE '2026-02-06', NULL, 'completed', NULL, 'EUR', NULL);
INSERT INTO orders VALUES (90008, 5, 1, NULL, 70.0, 'completed', NULL, 'EUR', NULL),           -- no date: the empty month; up to as_of
                          (90009, 11, 2, NULL, 45.0, 'refunded', NULL, 'USD', DATE '2026-03-05'),   -- in a dimension from a measure; refunded on a day, no order date
                          (90010, NULL, 3, DATE '2026-02-15', 90.0, 'completed', NULL, 'EUR', NULL); -- a guest: no customer, ranked by no trim
INSERT INTO events VALUES (90001, NULL, 9001, 1, TIMESTAMP '2026-02-03 10:00:00', 'view', 1),   -- an event without a customer
                          (90002, 9001, 9001, 1, TIMESTAMP '2026-02-03 10:05:00', 'view', 2),   -- a customer the table does not know
                          (90003, 9001, 9001, 2, TIMESTAMP '2026-02-03 10:30:00', 'purchase', 2),
                          (90004, 7, NULL, 3, TIMESTAMP '2026-02-04 09:00:00', 'view', 3),      -- no session
                          (90005, 7, NULL, 3, TIMESTAMP '2026-02-04 09:00:00', 'purchase', 3),  -- at the same time as the view
                          (90006, 8, 9002, 99, NULL, 'view', 1),                                -- no time
                          (90007, 8, 9002, 1, TIMESTAMP '2026-02-05 12:00:00', NULL, 1),        -- no type
                          (90008, 9004, 9003, 1, TIMESTAMP '2026-02-06 12:00:00', 'view', NULL), -- no product (the customer's only events)
                          (90009, 9004, 9003, 1, TIMESTAMP '2026-02-06 12:10:00', 'cart', NULL),
                          (90010, 9004, 9003, 1, TIMESTAMP '2026-02-06 12:20:00', 'purchase', 4),
                          -- two first steps at the same minute, of products in other categories: the key is in the categories of both
                          (90011, 9005, 9004, 1, TIMESTAMP '2026-02-07 09:00:00', 'view', 1),
                          (90012, 9005, 9004, 1, TIMESTAMP '2026-02-07 09:00:00', 'view', 3),
                          (90013, 9005, 9004, 1, TIMESTAMP '2026-02-07 09:30:00', 'purchase', 3);
INSERT INTO campaigns VALUES (7, 'paid', 99);                                             -- an agency the table does not know
INSERT INTO agencies VALUES (3, 'Idle');     -- a key written twice: of the agency no campaign has (no row multiplied; the answer says so)
INSERT INTO product_categories VALUES (2, NULL), (4, 99), (NULL, 1);                      -- no category, an unknown one, no product
INSERT INTO customer_segments VALUES (7, NULL), (8, 'b2b'), (8, 'b2b'), (9001, 'vip');      -- a segment of no customer the table knows
CREATE TABLE events_tz AS SELECT * REPLACE (timezone('UTC', event_time) AS event_time) FROM events;   -- the times as instants in UTC
-- every third without the time of the till; the books are a day off the till's time both ways (rung up up to 20 hours after the booked
-- event, or before it); one in seven never booked
CREATE TABLE till_sales AS
SELECT event_id AS sale_id, customer_id, campaign_id, CASE WHEN event_id % 7 <> 0 THEN CAST(event_time AS DATE) END AS booked,
       CASE event_id % 3 WHEN 1 THEN event_time - to_hours(20 * (event_id % 2)) WHEN 2 THEN event_time + INTERVAL 20 HOUR END AS sold_at
FROM events WHERE event_type = 'purchase';
"""


DIRTY = ["campaigns", "agencies", "orders", "customers", "ad_spend", "events", "events_tz", "till_sales", "fx_rates", "product_categories", "customer_segments"]


@pytest.fixture(scope="module")
def dirty():
    import duckdb
    from conftest import DATA
    c = duckdb.connect()
    c.execute(DATA)
    c.execute(DIRT)
    yield c
    MARKED_DATA.clear()
    c.close()


@pytest.fixture(scope="module")
def dirty_backend(dirty, backend):
    """(backend, model table -> name to read) with the dirty tables copied into it under the prefix d_."""
    from conftest import Backend
    if backend.other is None:
        return Backend("duckdb", dirty), {}
    for t in DIRTY:
        dirty.execute(f"CREATE OR REPLACE TABLE d_{t} AS SELECT * FROM {t}")
    b = Backend(backend.name, dirty, backend.other)
    return b, b.load(DIRTY, prefix="d_")


@pytest.fixture(scope="module")
def data(dirty):
    return Data(REF_MODEL, dirty)


MARKED_DATA: list[Data] = []


def held_data(held: list[Data], ref, con) -> Data:
    """The reference's rows of a model, read once and kept in `held`, for the connection they were read from: a worker may
    build the fixture again (the tests of a file do not always run one after another), and the old one is closed."""
    if not held or held[0].con is not con:
        held[:] = [Data(ref, con)]
    return held[0]


def marked_data(dirty) -> Data:
    """The reference's rows of the model with watermarks: read once, as the fixture `data` is (the tables are the same)."""
    return held_data(MARKED_DATA, MARKED_REF, dirty)


def nearly(req: dict) -> float:
    """The absolute difference allowed between two equal numbers: more under @delta, where two sums of some 1e8 are one number and their difference 0 or -1.9e-08."""
    return 1e-6 if "@delta(" in str(req["measures"]) + str(req.get("formulas")) else 1e-9


def same(a, b, rel: float = 1e-9, near: float = 1e-9) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == pytest.approx(b, rel=rel, abs=near)
    return a == b


def order(rows, width, flags=0):
    """Rows sorted by the flags of the total rows (the last columns), then by their keys."""
    return sorted(rows, key=lambda r: (*(bool(f) for f in r[len(r) - flags:len(r)]), *((v is None, v) for v in r[:width])))


@sharded(requests)
# dates written as SQL (23 Dec 2026): by month, by cohort and step of life, after as_of, in a window
# the step before each event and its number within the visit: in `by`, in filters, in a measure's condition
# what a counter grew by (23 Dec 2026): over gaps and falls, moved, in a window, by cohort; empty where a reading fell and the model refuses it
@case({"measures": ["climb", "climb_strict", "climbed_falls"], "by": ["category", "week"], "as_of": "2026-03-31", "totals": True})
@case({"measures": ["level_now", "climb", "level_now@parallel(-1, month)"], "by": ["month", "country"], "as_of": "2026-04-05", "totals": True})
@case({"measures": ["climb@D30", "climb@last(7, day)", "climb_strict@shift(-1, month)", "strict_falls@no_whales"], "by": ["cohort_month"], "as_of": "2026-04-05"})
@case({"measures": ["sold_week_after", "sold_n"], "by": ["month"], "as_of": "2026-02-20", "totals": True})
@case({"measures": ["sold_week_after@last(7, day)", "sold_week_after@shift(-1, month)"], "by": ["week"], "as_of": "2026-03-10", "period": ["2026-02-10", "2026-03-20"]})
@case({"measures": ["events_n", "sold_before_brought"], "by": ["paid_before", "nth_paid"], "as_of": "2026-03-01", "filters": {"cart_before": [1, 2, 3]}, "totals": True})
@case({"measures": ["sold_before_brought", "sold_before_brought@shift(-1, month)"], "by": ["month"], "as_of": "2026-02-20", "totals": True})
@case({"measures": ["events_n", "later_steps@no_whales"], "by": ["step_before", "nth_step"], "as_of": "2026-03-31", "filters": {"nth_step": {"between": [2, 4]}}, "totals": True})
@case({"measures": ["later_steps@D30", "events_n@share(step_before)"], "by": ["step_before", "month"], "as_of": "2026-05-04", "filters": {"category": ["toys"]}})
@case({"measures": ["settled_amount", "settled_n", "orders", "refunded_amount"], "by": ["month"], "as_of": "2026-03-10", "totals": True})
@case({"measures": ["settled_amount@D30", "settled_n@last(7, day)@paid", "settled_n@shift(-1, month)"], "by": ["cohort_month"], "as_of": "2026-04-01"})
# facts without a date (15 Dec 2026): counted by what they reach whatever as_of; no link to a period, a calendar key, a
# step of life, a filter on a part of a date; @ignore(period) reads them all; nested; a state of the row's time unreached
@case({"measures": ["undated_accounts", "orders", "plans_listed"], "by": ["acq_channel"], "as_of": "2026-03-01"})
@case({"measures": ["undated_accounts", "undated_de@ignore(period)", "undated_channel", "orders"], "by": ["country"], "period": ["2026-02-01", "2026-02-28"],
       "as_of": "2026-03-01"})
@case({"measures": ["undated_accounts", "undated_channel", "orders"], "by": ["month"], "as_of": "2026-03-01", "totals": True})
@case({"measures": ["orders", "revenue@shift(-1, month)", "arpu@D7"], "by": ["month"], "filters": {"month": ["2026-01", "2026-03"]}, "as_of": "2026-04-30",
       "period": ["2026-01-01", "2026-04-30"]})
@case({"measures": ["undated_accounts@no_whales", "orders"], "by": ["plan_then", "life_week"], "filters": {"day_of_week": [1, 2]}, "as_of": "2026-04-01"})
# sessions of instants (23 Dec 2026): a distinct count of them, cut at the midnight of the zone read or not, by what a session's own table says
@case({"measures": ["sittings", "day_sittings", "tz_events"], "by": ["month", "sitting_steps"], "as_of": "2026-03-20", "totals": True})
@case({"measures": ["day_sittings", "sittings@shift(-1, week)"], "by": ["week"], "filters": {"sitting_steps": {"gt": 1}}, "as_of": "2026-04-01", "timezone": "Asia/Kolkata"})
# episodes (23 Dec 2026): memberships in force, ended and by what they have, as of a day after which most of their ends are not known
@case({"measures": ["members", "members_left", "members_basic", "terms_held"], "by": ["month", "terms_of"], "as_of": "2026-02-10", "totals": True})
@case({"measures": ["members@D30", "members_left@shift(-1, month)", "subscribers"], "by": ["cohort_month", "last_plan"], "as_of": "2026-04-30", "filters": {"terms_of": {"gt": 1}}})
# the first and the last value per customer (15 Dec 2026): as of as_of (a customer without a row by then has none), on any
# fact of the customer, as a filter and in a condition; the last event in the request's zone
@case({"measures": ["orders", "revenue", "new_customers@D7", "subscribers"], "by": ["first_channel"], "as_of": "2026-03-01"})
@case({"measures": ["orders", "revenue", "spend"], "by": ["same_channel", "spender"], "as_of": "2026-03-01"})
@case({"measures": ["new_customers", "orders@spender_big", "tz_events"], "by": ["spender_country", "late"], "as_of": "2026-04-10"})
@case({"measures": ["revenue@D7", "subscribers"], "by": ["late", "month"], "filters": {"same_channel": ["other"]}, "as_of": "2026-03-20",
       "period": ["2026-01-01", "2026-03-31"]})
@case({"measures": ["orders", "buyers@came_paid"], "by": ["last_status", "month"], "as_of": "2026-02-15", "period": ["2026-01-01", "2026-02-28"]})
@case({"measures": ["orders", "revenue", "buyers"], "by": ["amount_band", "month"], "filters": {"amount_band": {"not": [300]}}, "as_of": "2026-03-20"})
@case({"measures": ["tz_events", "revenue"], "by": ["last_event_tz"], "filters": {"first_plan": ["basic"]}, "as_of": "2026-03-20"})
@case({"measures": ["orders", "tz_events"], "by": ["first_plan", "last_event_tz"], "as_of": "2026-01-10", "timezone": "Asia/Kolkata"})
# parts of a date (15 Dec 2026): of the row's date, moved by a shift, of the cohort date under a life window; the hour in
# the model's or the request's zone; filled with the values the days of `period` known by as_of have, with the calendar
# keys of the same date (no 31st under February) and only the days a filter on a part keeps; a state refused
@case({"measures": ["orders", "revenue@shift(-1, day)", "arpu@D7", "tz_events"], "by": ["day_of_week"], "as_of": "2026-04-30",
       "period": ["2026-02-01", "2026-03-31"]})
@case({"measures": ["tz_events", "orders", "buyers@paid"], "by": ["hour_of_day"], "as_of": "2026-03-20", "filters": {"day_of_week": [6, 7]},
       "timezone": "Asia/Kolkata"})
@case({"measures": ["orders", "revenue@total(month)"], "by": ["month", "day_of_month"], "period": ["2026-02-01", "2026-03-31"], "as_of": "2026-03-15"})
@case({"measures": ["new_customers@D7", "orders"], "by": ["cohort_month", "day_of_week"], "as_of": "2026-04-01"})
@case({"measures": ["subscribers", "orders"], "by": ["day_of_week"], "as_of": "2026-04-01"})
@case({"measures": ["orders@ignore(day_of_week)", "orders", "tz_events"], "by": ["week"], "filters": {"day_of_week": {"between": [1, 5]}},
       "period": ["2026-02-01", "2026-03-15"], "as_of": "2026-03-10"})
@case({"measures": ["orders", "spend", "tz_events@shift(-1, week)"], "by": ["day", "month_of_year"], "filters": {"hour_of_day": {"lt": 12}},
       "period": ["2026-03-25", "2026-04-05"], "as_of": "2026-04-03"})
# a forecast fitted the rows `fill` adds between the end of `period` and as_of as zeros (March 0, April 0: the line went
# negative), and the partly lived last row of a life window (review 1, 9 Dec 2026): only whole rows are fitted and scored
@case({"measures": ["orders", "f1"], "by": ["month"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-04-30",
       "formulas": {"f1": "forecast(orders, 2, linear)"}})
@case({"measures": ["revenue@D30", "f1", "f2"], "by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-30",
       "formulas": {"f1": "forecast(revenue@D30, 2, moving, 2)", "f2": "zscore(revenue@D30, 2)"}})
# a period that starts inside a month, a forecast by week next to months (every date key filled), fewer values than k
@case({"measures": ["orders", "f1", "f2"], "by": ["week", "month"], "period": ["2026-02-11", "2026-03-20"], "as_of": "2026-03-12",
       "formulas": {"f1": "forecast(orders, 3, moving, 9)", "f2": "anomaly(orders, 2, 1.5)"}})
@case({"measures": ["orders@shift(1, month)", "f1"], "by": ["month"], "period": ["2026-01-10", "2026-04-30"], "as_of": "2026-04-10",
       "formulas": {"f1": "forecast(orders@shift(1, month), 2, holt, 0.5, 0.2)"}})
# a measure of another anchor that ignores `period`, in the rows a forecast adds past it: the value of its rows there,
# as of the anchor in use (the reference emptied every such row of another anchor until 14 Dec 2026: 88.6 against
# empty in April, found by a drawn request); a derived one by a step of life, a count by week; and windows there, which ClickHouse
# and Trino made 0 (their windows' keys were the periods of `period` only, 14 Dec 2026)
@case({"measures": ["spread@anchor(signup)@ignore(period, country)", "f1"], "by": ["month", "lifecycle_week"], "as_of": "2026-04-29",
       "period": ["2026-01-31", "2026-03-02"], "formulas": {"f1": "forecast(buyers, 3, holt, 0.5, 0.2)"}, "guards": False})
@case({"measures": ["orders@anchor(signup)@ignore(period)", "revenue@anchor(signup)@last(7, day)@ignore(period)", "revenue@last(7, day)@ignore(period)", "f1"],
       "by": ["week", "channel"], "as_of": "2026-03-10", "period": ["2026-02-01", "2026-03-08"], "formulas": {"f1": "forecast(orders, 2, linear)"}})
# complete(x) by a cohort's retail month: the month's last day was written as a shift by retail months (an AssertionError)
@case({"measures": ["orders", "f1", "f2"], "by": ["country"], "as_of": "2026-04-01", "totals": True, "sort": [["f1", "desc"], ["country", "asc"]],
       "formulas": {"f1": "CASE WHEN orders > 20 THEN 'up' ELSE 'down' END", "f2": "f1"}, "having": {"f2": {"not": ["sideways"]}}})   # a label
@case({"measures": ["f1", "f2", "f3"], "by": ["week"], "as_of": "2026-03-10",     # outside their domain: empty
       "formulas": {"f1": "sqrt(orders - 12)", "f2": "ln(orders - 12) + power(orders - 12, -1)", "f3": "power(orders - 12, 0.5) + exp(orders)"}})
@case({"measures": ["new_customers@D30", "f1"], "by": ["cohort_retail_month"], "as_of": "2026-03-20", "formulas": {"f1": "complete(new_customers@D30)"}})
# states on days of life, trimmed and ranked by, @ignore(period), a dimension from a state; a funnel's step @ignore(period)
@case({"measures": ["aov@share(no_top_mrr)"], "by": ["segment"], "as_of": "2026-01-11", "cohort": "last 7 days", "totals": True})  # ranked by a state through a bridge: refused
@case({"measures": ["orders@no_top_mrr@total@last(7, day)"], "by": ["segment"], "as_of": "2026-04-19"})  # its rows would come from one: refused too
@case({"measures": ["aov@share(no_top_mrr)"], "by": ["acq_up", "lifecycle_month"], "as_of": "2026-01-11", "totals": True, "subtotals": True})  # ranked by a state by lifecycle: refused
@case({"measures": ["buyers@shift(-1, month)", "orders@shift(2, day)", "revenue@shift(-1, month)@last(7, day)"], "by": ["week", "lifecycle_week"],
       "as_of": "2026-03-20", "period": ["2026-02-01", "2026-03-10"]})          # a shifted row keeps the lifecycle of its own date
@case({"measures": ["subscribers@DAY29", "mrr@D7", "subscription_days@DAY2+", "subscribers_at_start@life(1, 3)"], "by": ["cohort_month"],
       "as_of": "2026-04-01", "period": ["2026-01-01", "2026-02-15"]})
@case({"measures": ["mrr@ignore(period)", "subscribers@no_top_mrr", "revenue@no_top_mrr", "mrr@days_capped", "ended_subscriptions@ignore(period)"],
       "by": ["month"], "as_of": "2026-04-01", "period": ["2026-01-10", "2026-03-05"]})
@case({"measures": ["subscribers", "subscription_days", "orders"], "by": ["days_held", "stage_month"], "as_of": "2026-03-20", "period": ["2026-02-01", "2026-03-31"]})
@case({"measures": ["purchase.viewed", "purchase.bought@ignore(period)", "subscribers@ignore(period)"], "by": ["channel"], "as_of": "2026-04-30",
       "period": ["2026-02-01", "2026-02-28"]})
@case({"measures": ["arpu@D7@no_whales", "retention@DAY6", "roas@D7"], "by": ["cohort_month", "acq_channel"], "as_of": "2026-03-20"})
# a trim per a visit, an agency (spend has no customer, but an agency), a country with the rows without one left out; {as_of}
@case({"measures": ["revenue@big_visits_out", "aov@big_visits_out", "orders@top_country_out", "spend@agency_capped", "revenue@agency_capped",
                    "revenue@known_no_whales", "revenue@no_whales", "late_orders", "new_customers@lapsed", "buyers@big_visits_out@last(1, month)"],
       "by": ["month"], "as_of": "2026-04-01"})
@case({"measures": ["revenue@share(big_visits_out)", "orders@top_country_out", "late_orders@lapsed"], "by": ["channel"], "as_of": "2026-03-10",
       "period": ["2026-02-01", "2026-03-10"]})
@case({"measures": ["f1@vip"], "by": ["week", "acq_up"], "as_of": "2026-05-01", "cohort": ["2026-01-01", "2026-04-20"], "totals": True,
          "formulas": {"f1": "payback(buyers@de, buyers@de)"}})   # the empty payback of the totals row is a date, as in the rows
# funnels in a strict and any order, exclusions, times to convert; without keys from the start (windowFunnel on ClickHouse)
@case({"measures": ["strict_cart.carted", "strict_cart.minutes", "any_buy.bought", "any_buy.hours@paid"], "by": ["month"], "as_of": "2026-04-30",
       "period": ["2026-01-01", "2026-03-31"]})
@case({"measures": ["held_times.bought", "held_times.seconds", "held_times.to_cart", "checkout.hours_to_buy@ignore(period)"], "by": ["category"],
       "as_of": "2026-03-01", "period": ["2026-02-01", "2026-02-20"], "totals": True})
@case({"measures": ["purchase.bought", "product_purchase.carted@de", "session_purchase.bought", "checkout.bought"], "by": ["country"], "as_of": "2026-03-01"})
@case({"measures": ["purchase.carted", "product_purchase.bought", "strict_cart.carted"], "by": [], "as_of": "2026-03-01", "period": ["2026-01-15", "2026-02-15"]})
@case({"measures": ["purchase.carted@paid", "session_purchase.bought", "purchase_conversion@total(channel)"], "by": ["channel", "week"],
          "period": ["2026-02-01", "2026-02-20"], "filters": {"country": {"not": ["US"]}}, "as_of": "2026-03-01"})
@case({"measures": ["mixed@de", "spread@no_frequent", "refunds@share(big)"], "by": ["status"], "as_of": "2026-04-01",
          "period": ["2026-02-01", "2026-03-31"]})
@case({"measures": ["revenue@core", "cac@eu", "new_customers@D30@no_top1"], "by": ["month"], "as_of": "2026-05-01",
          "filters": {"acq_channel": ["paid"]}})
@case({"measures": ["orders@no_top50", "buyers@no_top50"], "by": ["day"], "as_of": "2026-03-01"})   # an entity without a score
@case({"measures": ["orders@orders_capped", "arpu@D7@capped", "revenue@share(capped)", "median_customer@capped"],
          "by": ["cohort_month", "life_week"], "as_of": "2026-04-15"})                          # caps: by a count, inside a life window
@case({"measures": ["signed_up@DAY0", "signed_up@D3", "signed_up"], "by": ["cohort_month"], "as_of": "2026-04-01"})
# another anchor: the sign-up cohorts, their life windows, steps, stages, trims and the per-customer dimension follow it
@case({"measures": ["conversion@D7", "signed_up", "new_customers@D14@no_whales", "revenue@D30@paid"], "by": ["cohort_month", "stage_month"],
          "as_of": "2026-04-01", "anchor": "signup", "cohort": ["2025-12-01", "2026-02-28"]})
@case({"measures": ["revenue@repeat_d7", "orders@life(7, 13)"], "by": ["orders_d7", "cohort_week"], "as_of": "2026-03-15", "anchor": "signup"})
@case({"measures": ["revenue", "spend"], "by": ["channel", "acq_up"], "as_of": "2026-04-01"})
@case({"measures": ["revenue@share(paid)@share(D7)"], "as_of": "2026-04-01"})
# the part of the row in the total over a dimension of `by`, under a filter on it, beside another key, of a measure that does not add up
@case({"measures": ["revenue@share(country)", "buyers@share(country, month)", "aov@paid@share(country)", "arpu@D7@share(country)"], "by": ["month", "country"],
       "as_of": "2026-04-01", "filters": {"country": ["DE", "FR"]}, "totals": True})
@case({"measures": ["week2"], "by": [], "as_of": "2026-01-15", "cohort": ["2026-01-01", "2026-01-02"]})  # the anchor fact's dates
@case({"measures": ["week2", "buyers@life(7, 13)", "revenue@life(1, 3)@no_whales", "new_customers@D3"], "by": ["cohort_week"], "as_of": "2026-03-01"})
@case({"measures": ["aov@eu@share(paid)"], "by": [], "as_of": "2026-01-11", "cohort": ["2026-01-01", "2026-01-01"]})  # pg_duckdb: IN lists
@case({"measures": ["revenue", "revenue@shift(-1, month)", "revenue@share(shift(-1, month))", "arpu@D7@shift(-1, month)@no_whales"],
          "by": ["month", "cohort_month"], "as_of": "2026-05-01", "period": ["2026-03-31", "2026-04-30"]})
@case({"measures": ["revenue@shift(-1, month)", "tips@shift(-1, month)", "orders@shift(-1, quarter)", "aov@shift(-1, month)@paid"],
          "by": ["day", "channel"], "as_of": "2026-05-31", "period": ["2026-02-26", "2026-05-31"]})   # no 30 February: empty
# comparisons: the moved rows up to as_of (a month that as_of cuts against the same days of the month before), a row
# after as_of empty; the difference and the relative change; a shift by the length of `period` (days, or whole months)
@case({"measures": ["revenue@shift(-1, month)", "revenue@relative_change(-1, month)", "aov@delta(-1, month)", "buyers@shift(1, week)@paid"],
       "by": ["month", "channel"], "as_of": "2026-03-20"})
@case({"measures": ["orders@shift(-1, period)", "arpu@D7@relative_change(-1, period)", "spend@delta(-1, period)"], "by": ["week"],
       "as_of": "2026-03-20", "period": ["2026-03-02", "2026-03-31"]})
@case({"measures": ["revenue@relative_change(-1, period)", "tips@shift(-2, period)"], "by": ["channel"], "as_of": "2026-05-01",
       "period": ["2026-03-01", "2026-04-30"]})
# named comparisons: share(X), delta(n, unit), relative_change(n, unit), anywhere among the other modifiers
@case({"measures": ["revenue@paid@D7@share(paid)", "revenue@D7@share(paid)", "revenue@paid@D7@share(D7)",
                    "revenue@paid@relative_change(-1, month)", "revenue@relative_change(-1, month)", "revenue@paid@delta(-1, month)"],
       "by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-05-01"})
@case({"measures": ["revenue@relative_change(-1, period)", "revenue@paid@relative_change(-1, period)", "revenue@paid@delta(-1, month)",
                    "revenue@D7@share(shift(-1, month))"], "by": [], "period": ["2026-03-01", "2026-03-20"], "as_of": "2026-04-30"})
@case({"measures": ["new_customers@shift(-1, month)", "revenue@D7@shift(-1, month)"], "by": ["cohort_day"], "as_of": "2026-05-31",
          "cohort": ["2026-03-27", "2026-03-31"]})
@case({"measures": ["buyers@shift(1, week)@paid", "spend@shift(-2, day)", "orders@life(1, 3)@shift(-1, quarter)"], "by": ["week"],
          "as_of": "2026-04-01", "cohort": ["2026-02-01", "2026-03-31"]})
# the model's calendar: a shift by a retail year by day (a least() of dates in the test of a day found), refunds on their own date
@case({"measures": ["orders@shift(-1, retail_year)", "refunds@shift(1, retail_week)", "refunded_amount@last(1, fiscal_quarter)"], "by": ["day"],
       "as_of": "2027-03-31", "period": ["2027-01-25", "2027-02-05"]})
@case({"measures": ["refunds", "orders@shift(-1, fiscal_quarter)", "revenue@to_date(retail_month)"], "by": ["retail_month", "stage_retail_month"],
       "as_of": "2026-05-20", "period": "this retail_year"})
@case({"measures": ["buyers", "arpu@D7@no_whales", "revenue@share(paid)", "cac"], "by": ["acq_channel", "cohort_month"],
          "as_of": "2026-04-01", "totals": True})
@case({"measures": ["arpu@D7@no_whales", "revenue@share(paid)", "spend"], "by": ["country"], "as_of": "2026-04-01",
          "filters": {"country": {"not": ["DE"]}, "amount": {"between": [50, None]}}})
@case({"measures": ["buyers", "new_customers"], "by": ["acq_channel"], "as_of": "2026-04-01", "filters": {"country": {"empty": True}}})
@case({"measures": ["revenue@total(country)", "arpu@D7@no_whales@total(month)", "spend@ignore(country)", "buyers@share(ignore(country))"],
          "by": ["month", "country"], "as_of": "2026-04-01", "filters": {"country": {"not": ["DE"]}}})
@case({"measures": ["revenue@total(country)", "orders@no_top50@ignore(channel)"], "by": ["country"], "as_of": "2026-04-01",
          "filters": {"channel": ["paid"]}})
@case({"measures": ["new_customers@total"], "by": ["cohort_week", "acq_channel"], "as_of": "2026-04-01", "totals": True})
@case({"measures": ["aov@last(7, day)", "aov@ignore(period)@last(7, day)"], "by": ["acq_up"], "as_of": "2026-01-11",   # two ends of a window
          "period": ["2026-01-01", "2026-01-01"], "totals": True, "fill": False})
@case({"measures": ["revenue@ignore(period)", "arpu@D7@no_whales@ignore(period)", "buyers@last(7, day)@ignore(period)", "orders@share(ignore(period))",
                       "new_customers@ignore(period)@total(month)"], "by": ["country", "month"], "as_of": "2026-04-01", "period": ["2026-02-10", "2026-03-05"]})
@case({"measures": ["revenue@by(country)", "arpu@D7@no_whales@by(cohort_month)", "buyers@by(country, month)@total(month)", "orders@by(status)"],
          "by": ["cohort_month", "country", "channel"], "as_of": "2026-04-01", "subtotals": ["cohort_month"]})
@case({"measures": ["buyers", "arpu@D7@no_whales", "median_customer", "buyers@total(channel)", "balance"], "by": ["country", "channel", "month"],
          "as_of": "2026-04-01", "period": ["2026-02-01", "2026-03-31"], "subtotals": True, "totals": True})    # distinct, trim, nested, state
@case({"measures": ["signed_up@ignore(channel, amount)", "new_customers@total(month)"], "by": ["month"], "as_of": "2026-02-10",   # no rows
          "filters": {"amount": [40.0]}})
@case({"measures": ["orders_d30_each", "min_trimmed@eu", "median_status@total(month)", "max_channel_spend", "per_buyer_ratio@D7"],
          "by": ["month"], "as_of": "2026-04-01", "filters": {"country": {"not": ["US"]}}})
@case({"measures": ["campaigns_per_customer@no_whales", "weakest_country", "median_customer@shift(-1, month)", "sum_country@ignore(country)", "median_order"],
          "by": ["cohort_month", "country"], "as_of": "2026-04-01", "filters": {"country": ["DE", "FR"]}, "totals": True})
@case({"measures": ["campaigns_per_customer", "max_channel_spend", "median_customer"], "by": [], "as_of": "2026-01-11",   # ClickHouse: nan, 0
          "cohort": ["2026-01-01", "2026-01-01"], "filters": {"acq_channel": ["paid"]}})
@case({"measures": ["buyers", "buyers@last(7, day)", "revenue@to_date(month)@paid", "median_customer@last(1, month)", "spend@to_date"],
          "by": ["week", "country"], "as_of": "2026-03-20", "period": ["2026-02-10", "2026-04-30"]})
@case({"measures": ["revenue@to_date(year)@shift(-1, month)", "orders@last(2, week)@total(month)", "aov@share(last(7, day))"],
          "by": ["month", "status"], "as_of": "2026-04-01", "filters": {"country": {"not": ["US"]}}, "totals": True})
@case({"measures": ["buyers@last(30, day)"], "by": [], "as_of": "2026-03-01"})
@case({"measures": ["aov@share(last(7, day))"], "by": [], "as_of": "2026-01-11", "period": ["2026-01-13", "2026-01-13"]})  # as_of first
# dimensions from measures: counted up to as_of, in their own context, as a filter, a breakdown and a condition
@case({"measures": ["revenue@big_spender", "new_customers", "orders@two_paid"], "by": ["month"], "as_of": "2026-02-01",
          "filters": {"spent": {"between": [500, 2000]}}})
@case({"measures": ["buyers@D7", "median_order@cheap_d30"], "by": ["paid_orders_d7"], "as_of": "2026-03-01", "period": ["2026-02-01", "2026-02-20"]})
# a shift moves the dates and keeps each row's cohort, of its flows and its states (review of 20 Dec 2026); a row whose days a
# month back fall on days the row before reads already (the week of 30 March) reads none, its opening and close on the same day
@case({"measures": ["open_tickets_before@shift(-1, month)", "tickets_opened@shift(-1, month)", "tickets_closed@shift(-1, month)", "open_tickets@shift(-1, month)"],
       "by": ["cohort_month", "month"], "as_of": "2026-03-31", "period": ["2026-01-01", "2026-03-31"]})
@case({"measures": ["subscribers@parallel(-1, month)", "new_subscriptions@parallel(-1, month)", "revenue@shift(-7, day)", "subscribers_at_start@shift(-1, week)"],
       "by": ["cohort_week", "month"], "as_of": "2026-04-20", "cohort": ["2026-02-01", "2026-03-15"]})
@case({"measures": ["open_tickets_before@shift(-1, month)", "tickets_closed@shift(-1, month)", "open_tickets@shift(-1, month)", "subscribers@shift(-1, month)"],
       "by": ["week"], "as_of": "2026-04-30", "period": ["2026-03-23", "2026-03-31"]})
# whole periods (parallel): a month cut by as_of reads the whole month before; a quarter, the months it moves to; a state its close
@case({"measures": ["orders@parallel(-1, month)", "subscribers_at_start@parallel(-1, month)", "revenue@no_whales@parallel(-1, month)",
                    "median_aov@parallel(-1, month)"], "by": ["quarter", "country"], "as_of": "2026-03-10", "totals": True})
@case({"measures": ["orders@parallel(1, month)@total(month)", "subscription_days@parallel(-1, fiscal_quarter)", "closed_own@parallel(-1, month)"],
       "by": ["fiscal_year", "channel"], "as_of": "2026-04-20", "period": ["2026-02-10", "2026-04-30"]})
# the ends a cap made and the rows' own ends: by day and a dimension, shifted, in a window, under a filter and a share
@case({"measures": ["closed_own", "closed_by_cap@shift(-1, month)", "closed_by_cap@share(de)", "closed_own@last(7, day)"],
          "by": ["day", "country"], "as_of": "2026-02-10", "period": ["2026-01-20", "2026-02-10"], "totals": True})
# a balance filtered by the plan in force on dirty data (an entity's rows of both)
@case({"measures": ["balance"], "by": ["cohort_week"], "as_of": "2026-01-19", "filters": {"plan_then": ["pro"]}, "totals": True, "fill": False})
@case({"measures": ["balance"], "by": ["acq_up"], "as_of": "2026-01-19", "filters": {"plan_then": ["pro"]}, "totals": True, "fill": False})
@case({"measures": ["open_tickets_before", "f1"], "by": [], "as_of": "2026-01-11", "cohort": "last 7 days",   # the day before the data
          "filters": {"acq_channel": ["paid"]}, "formulas": {"f1": "aov / nullif(aov, 0)"}, "having": {"open_tickets_before": {"between": [None, 0.2505]}}})
@case({"measures": ["f1", "f2", "orders"], "by": ["life_week", "acq_channel"], "as_of": "2026-04-01", "cohort": ["2026-01-01", "2026-02-28"],
          "formulas": {"f1": "payback(buyers, orders)", "f2": "payback(buyers@paid, orders)"}, "totals": True})   # payback along steps of life
@case({"measures": ["f1", "f2", "f3"], "by": ["cohort_month", "life_week"], "as_of": "2026-04-01",      # the step of life second: still along it
          "formulas": {"f1": "payback(buyers, orders)", "f2": "running(orders)", "f3": "rank(buyers)"}})
@case({"measures": ["f1", "orders"], "by": ["acq_channel", "life_week"], "as_of": "2026-04-01", "cohort": ["2026-01-01", "2026-02-28"],
          "formulas": {"f1": "payback(buyers, orders)"}})
# nested over a formula and dimensions of any measure: trims rank within the outer row, not within a group; a shift
@case({"measures": ["median_aov", "avg_aov@no_whales", "arpu_each@D7", "aov_mix@paid"], "by": ["month"], "as_of": "2026-04-01"})
@case({"measures": ["median_aov_status@total(month)", "arppu_country", "daily_revenue@ignore(country)", "aov_week@shift(-1, month)"],
          "by": ["month", "country"], "as_of": "2026-04-01", "filters": {"country": {"not": ["US"]}}, "totals": True})
@case({"measures": ["tips_day@capped", "spent_day@core", "aov_week@eu"], "by": ["cohort_month"], "as_of": "2026-05-01", "period": ["2026-02-01", "2026-03-31"]})
# a customer left out of a dimension's measure is empty for it (a trim, a filter on the customer); a bin below the first edge;
# the orders without a date count in it, as in the empty month of an answer
@case({"measures": ["new_customers", "revenue", "orders@paid"], "by": ["aov_de", "orders_acq"], "as_of": "2026-03-15"})
@case({"measures": ["revenue", "buyers"], "by": ["kept_orders", "month"], "as_of": "2026-02-15", "totals": True})
@case({"measures": ["aov_mix"], "by": ["kept_orders", "acq_up"], "as_of": "2026-04-06", "cohort": "this year", "anchor": "signup",
          "filters": {"wallet_then": ["high"]}, "totals": True, "fill": False, "subtotals": True})
@case({"measures": ["revenue", "new_customers@aov_band", "orders@was_big", "buyers@median_low"], "by": ["aov_each"], "as_of": "2026-03-15",
          "filters": {"visit_aov": [100]}})
@case({"measures": ["median_aov@shift(-1, month)", "arpu_each@shift(-1, month)"], "by": ["day"], "as_of": "2026-05-31", "period": ["2026-03-27", "2026-04-02"]})
# through bridges: a breakdown, a filter on the same table, @total and @ignore, a trim, nested per a bridged dimension
@case({"measures": ["revenue", "buyers@no_whales", "arpu@D7", "top_segment", "revenue@share(vip)"], "by": ["segment"], "as_of": "2026-04-01",
          "totals": True})
@case({"measures": ["events_n@toys", "viewers@total(category)", "carts@gift_or_paid", "median_category"], "by": ["department", "month"],
          "as_of": "2026-04-01", "filters": {"category": {"not": ["books"]}, "segment": ["vip", "b2b"]}})
@case({"measures": ["events_n", "viewers@ignore(segment)", "viewers@last(7, day)"], "by": ["category", "segment", "week"], "as_of": "2026-03-01",
          "period": ["2026-02-01", "2026-02-28"], "filters": {"segment": {"empty": True}}})
@case({"measures": ["revenue", "spend", "new_customers@shift(-1, month)"], "by": ["acq_agency", "agency"], "as_of": "2026-04-01"})
# Oracle: GREATEST is NULL when one value is (DuckDB's leaves it out); NULLIF of an empty part's typed NULL fails (ORA-00932)
@case({"measures": ["any_buy.bought", "f1"], "by": ["acq_up"], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup", "totals": True,
          "fill": False, "formulas": {"f1": "greatest(any_buy.bought, any_buy.hours)"}, "having": {"f1": {"not": [0]}}})
@case({"measures": ["any_buy.bought@share(paid)"], "by": ["acq_up", "life_week"], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup"})
# a state read as running totals or on days, its value read through a dimension (the customer's country, a state's value)
@case({"measures": ["aov", "f1"], "by": ["day", "acq_up"], "as_of": "2026-01-11", "totals": True, "fill": False, "subtotals": True,
          "formulas": {"f1": "round(round(aov, 9) / 9.7, 5)"}})    # a round within a round: PostgreSQL rounds only a numeric
@case({"measures": ["aov", "f1"], "by": ["acq_up", "month"], "as_of": "2026-01-11", "period": "last 7 days",   # ClickHouse computes
          "cohort": ["2026-01-01", "2026-01-01"], "anchor": "signup", "filters": {"acq_agency": ["Northwind"]},     # 0 / 0 under a NULL:
          "totals": True, "fill": False, "subtotals": True,                                                      # a NaN cast to a decimal
          "formulas": {"f1": "CASE WHEN round(aov, 9) > round(aov, 9) THEN 1 ELSE 0 END"}})                      # failed the statement
@case({"measures": ["mrr_de", "basic_mrr", "mrr_high", "de_days", "customer_days"], "by": ["month", "plan_then"], "as_of": "2026-04-01",
          "period": ["2026-01-01", "2026-03-31"], "filters": {"acq_agency": ["Northwind"]}})
@case({"measures": ["revenue@D30", "orders", "arpu_each@D7", "buyers@life(1, 3)", "f1"], "by": ["month", "cohort_week"], "as_of": "2026-03-10",
          "period": ["2026-01-01", "2026-03-31"], "formulas": {"f1": "buyers@life(7, 13) / nullif(new_customers, 0)"}})   # cohorts too young: empty
# a trim in a window by a step of life ranks without the step (the reference ranked within it: 0.9655 for 0.875)
@case({"measures": ["aov@total(month)@share(week)", "new_customers@no_top_usd@to_date(month)@share(life(0, 2))"], "by": ["life_week", "week"],
          "as_of": "2026-04-23", "period": ["2026-01-01", "2026-03-09"], "cohort": ["2026-01-01", "2026-03-09"], "totals": True, "fill": False,
          "having": {"aov@total(month)@share(week)": {"not": [0]}}})
# payback along a month is a month: `having` on it takes `empty` only (a number refused by both), not a number
@case({"measures": ["f1"], "by": ["month", "acq_up"], "as_of": "2026-04-01", "totals": True, "formulas": {"f1": "payback(orders, orders)"},
          "having": {"f1": {"between": [0.5, 2.5]}}})
@case({"measures": ["f1", "orders"], "by": ["month", "acq_up"], "as_of": "2026-04-01", "totals": True, "formulas": {"f1": "payback(orders, orders)"},
          "having": {"f1": {"empty": False}}})
# payback along a month or a cohort compared with days, along a step with steps; a day against a step is refused by both
@case({"measures": ["f1", "orders"], "by": ["month", "acq_up"], "as_of": "2026-04-01", "totals": True, "formulas": {"f1": "payback(new_customers, buyers)"},
          "having": {"f1": {"lt": "2026-03-01"}}})       # January kept, March dropped
@case({"measures": ["f1"], "by": ["cohort_month", "country"], "as_of": "2026-06-30", "formulas": {"f1": "payback(new_customers, orders)"},
          "having": {"f1": {"between": ["2026-03-15", "2026-05-01"], "not": ["2026-02-01"]}}})     # April kept, never dropped
@case({"measures": ["f1"], "by": ["cohort_month", "life_week"], "as_of": "2026-06-30", "formulas": {"f1": "payback(buyers, new_customers)"},
          "having": {"f1": {"between": [None, 1]}}})
@case({"measures": ["f1"], "by": ["cohort_month", "life_week"], "as_of": "2026-06-30", "formulas": {"f1": "payback(buyers, new_customers)"},
          "having": {"f1": {"gt": "2026-02-01"}}})
@case({"measures": ["f1"], "by": ["week"], "as_of": "2026-06-30", "formulas": {"f1": "payback(orders, buyers)"}, "having": {"f1": {"gt": 2}}})
# PostgreSQL misjudges the rows of a fact (1 for thousands) and nests loops over what it joins to them: the pieces of the
# calendar were made again from 100 000 numbers, a state in force (wallet_then) found again, for every row (over 30 s);
# computed once each (MATERIALIZED), 0.02 s
@case({"measures": ["mrr_high@shift(-2, day)@total@share(category)", "buyers@de@vip"], "by": ["week", "acq_up"], "as_of": "2026-05-01",
          "cohort": ["2026-01-01", "2026-04-20"], "fill": False})
# a dimension from a measure (aov_each) joined to a fact under a filter on a state in force: over 30 s, 0.05 s once computed apart
@case({"measures": ["aov_mix", "f1@acq_paid"], "by": ["aov_each", "acq_up"], "as_of": "2026-04-08", "filters": {"tier_then": {"empty": False}},
          "formulas": {"f1": "coalesce(tip_share@usd_big@to_date(week)@acq_paid, 0) + 2.5"}, "having": {"aov_mix": {"empty": False}}})
# a distinct count over the days rows hold: joined on n <= the row's days, PostgreSQL read all 100 000 numbers for every
# row and piece of the calendar (over 60 s); the numbers generated for each row, 0.05 s
@case({"measures": ["customer_days@total(month)@to_date(week)"], "by": ["acq_agency", "month"], "as_of": "2026-05-31", "anchor": "signup",
          "totals": True, "formulas": {"f1": "new_customers / nullif(first(new_customers), 0)"}})
# pg_duckdb 1.2.2: "Invalid Filter" when a dimension from a measure (orders_d7) was a MATERIALIZED CTE read in two places
@case({"measures": ["viewers", "f1"], "by": ["orders_d7"], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup", "totals": True,
          "fill": False, "formulas": {"f1": "aov / nullif(aov, 0)"}})
# a request's `or`: an OR over a dimension through a bridge, a state and a dimension from a measure, read without its
# parts on the ignored dimensions, in an inner statement (nested), a life window and the totals row
@case({"measures": ["revenue@ignore(country)", "median_aov@ignore(plan_then)", "buyers@D7", "orders@ignore(segment, visit_orders)"],
          "by": ["channel"], "as_of": "2026-04-01", "totals": True,
          "filters": {"and": [{"or": [{"country": "DE", "plan_then": ["pro"]}, {"segment": "vip"}, {"visit_orders": {"between": [2, None]}}]},
                            {"or": [{"status": "completed"}, {"country": {"empty": True}}]}]}})
# `having` on a measure the answer does not show, read through another role of its table: the request's role paths are
# read in the keys of `having` too
@case({"measures": ["aov", "f1"], "by": [], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup",
       "filters": {"acq_agencies__agency": ["Northwind"], "acq_agency": ["Northwind"], "and": [{"acq_agencies__agency": ["Northwind"]}]},
       "formulas": {"f1": "aov / nullif(aov, 0)"}, "having": {"aov": {"not": [0]}, "aov@share(acq_campaigns__channel)": {"not": [0]}}})
# the reference read rank(x) but not rank(-x), the smallest first
@case({"measures": ["aov", "f1"], "by": ["country"], "as_of": "2026-01-11", "anchor": "signup", "filters": {"acq_agency": ["Northwind"]},
       "totals": True, "fill": False, "formulas": {"f1": "rank(-orders, country)"}, "having": {"aov": {"between": [0.2505, 0.2505]}}})
@case({"measures": ["orders", "f1"], "by": ["country", "month"], "as_of": "2026-05-31", "formulas": {"f1": "rank(-orders, month)"}})
# a month says its quarter: 1 in every row until 23 Dec 2026; a quarter does not say its month
@case({"measures": ["orders", "f1", "f2"], "by": ["month", "quarter"], "as_of": "2026-05-31", "totals": True, "formulas": {"f1": "rank(orders)", "f2": "rank(-orders)"}})
@case({"measures": ["orders", "f1"], "by": ["fiscal_quarter", "month", "country"], "as_of": "2026-05-31", "subtotals": True, "formulas": {"f1": "rank(orders)"}})
# dimensions of the request's period, of dates of their own and around the period, in bins of one width; @anchor(name)
@case({"measures": ["revenue@D7@anchor(signup)", "orders@period_busy"], "by": ["q1_paid", "period_aov"], "as_of": "2026-03-20",
       "period": ["2026-02-10", "2026-03-05"]})
@case({"measures": ["buyers@anchor(signup)", "conversion@D7@anchor(signup)", "revenue"], "by": ["cohort_month", "signup_d7"], "as_of": "2026-04-20",
       "filters": {"order_pairs": {"between": [2, None]}}})
# another anchor's measure with no link to a filter's dimension: empty, as without @anchor, not 0
@case({"measures": ["ended_subscriptions@anchor(signup)"], "by": [], "as_of": "2026-01-11", "cohort": "last 7 days",
       "filters": {"acq_agencies__agency": ["Northwind"], "and": [{"agency": ["Bluefin"]}]}})
# a state of another anchor: the day its data starts is checked in the inner statement (PostgreSQL: no CTE of it outside)
@case({"measures": ["avg_subscriptions@share(anchor(signup))", "f1"], "by": ["acq_up"], "as_of": "2026-01-11", "filters": {"agency": ["Bluefin"]},
       "totals": True, "fill": False, "formulas": {"f1": "aov / nullif(aov, 0)"}})
# complete(x) of a life window every cohort of `cohort` is too young for: x is empty there, and complete still reads its window
@case({"measures": ["aov", "f1"], "by": ["month"], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup", "fill": False,
       "formulas": {"f1": "complete(orders@D30)"}})
# the rows of a nested measure @total are those of the measure without it, its inner trim ranking within each key too
@case({"measures": ["median_aov@no_top50@total"], "by": ["kept_orders"], "as_of": "2026-01-29", "fill": False})
# a measure of the ends of rows: `where` on a dimension of a state reads it when the row ends, as a filter does
@case({"measures": ["tickets_closed"], "by": [], "as_of": "2026-02-10", "filters": {"and": [{"tier_then": ["entry"]}]}})
# a trim ranked by a state by a second time axis: the state's rows keep the entity's date the axis counts from
@case({"measures": ["aov@share(no_top_mrr)"], "by": ["acq_up", "account_week"], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup",
       "totals": True, "fill": False})
@case({"measures": ["aov@no_top_mrr@last(7, day)"], "by": ["account_hour"], "as_of": "2026-01-11", "fill": False})
# a window over a shift by months, its trim ranked by a state: the state's rows are not moved (no __date0)
@case({"measures": ["aov@shift(-1, quarter)@no_top_mrr@last(7, day)"], "by": ["acq_up"], "as_of": "2026-01-11", "anchor": "signup", "totals": True})
# payback along an axis is a step, a number `having` compares; empty in the subtotal rows without the axis (a date there)
@case({"measures": ["aov", "f1"], "by": ["month", "account_week", "acq_up"], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup",
       "filters": {"and": [{"acq_agency": ["Northwind"]}]}, "totals": True, "subtotals": True, "fill": False, "formulas": {"f1": "payback(orders, orders)"}})
@case({"measures": ["aov", "f1"], "by": ["month", "account_week"], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup",
       "filters": {"and": [{"acq_agency": ["Northwind"]}]}, "totals": True, "fill": False, "formulas": {"f1": "payback(orders, orders)"}, "having": {"f1": {"not": [0]}}})
# weeks `fill` adds after as_of: a measure with rows there has their value, one without (made rows or not) is empty, not 0
@case({"measures": ["orders@ignore(period)@big_spender", "orders@ignore(period)", "tickets_closed"], "by": ["week"], "as_of": "2026-01-11",
       "period": ["2026-01-04", "2026-04-28"]})
# a formula with a measure too young for its life window (a NULL) read by `having`: ClickHouse folded NULL + x to a
# constant and refused the WHERE over it (code 44)
@case({"measures": ["mixed"], "by": [], "as_of": "2026-01-11", "cohort": ["2026-01-06", "2026-01-06"], "anchor": "signup",
       "having": {"mixed": {"not": [0]}}})
# a measure next to a forecast counted the rows of the periods it fills past `period` (to 30 April here, not 21 March),
# so its value depended on whether the forecast was asked (alone = together, 9 Dec 2026): the forecast adds rows only
@case({"measures": ["campaigns_used@share(after(2026-03-01))", "f1"], "by": ["fiscal_quarter", "spent_bins"], "as_of": "2026-02-16", "cohort": "last 7 days",
       "anchor": "signup", "period": ["2026-01-01", "2026-03-21"], "formulas": {"f1": "forecast(orders, 3, moving, 2)"}})
@case({"measures": ["orders", "f1"], "by": ["fiscal_quarter"], "as_of": "2026-02-16", "period": ["2026-01-01", "2026-03-21"], "totals": True,
       "formulas": {"f1": "forecast(orders, 3, moving, 2)"}})
# the band of an anomaly (15 Dec 2026): values exactly where the flag has one, empty in the total rows; a flag on one side
@case({"measures": ["orders", "f1", "f2"], "by": ["week", "channel"], "as_of": "2026-04-02", "period": "last 12 weeks", "subtotals": True, "totals": True,
       "formulas": {"f1": "expected_high(orders, 3, 1.2, mad) - expected_low(orders, 3, 1.2, mad)", "f2": "anomaly(orders, 4, 1, above)"}, "having": {"f2": {"not": [True]}}})
# forecasts: rows added for the periods they fill, the rows flagged; in subtotal rows by month, along their own rows
@case({"measures": ["orders", "f1@paid"], "by": ["month", "channel"], "as_of": "2026-03-20", "period": ["2026-01-01", "2026-03-31"],
       "formulas": {"f1": "forecast(buyers, 3, holt, 0.5, 0.2)"}, "subtotals": True, "totals": True})
@case({"measures": ["f1"], "by": ["week", "country"], "as_of": "2026-04-02", "period": "last 9 weeks",
       "formulas": {"f1": "forecast_low(orders, 2, linear, 0.9) + forecast(new_customers, 2, smooth, 0.4)"}})
# smoothing that runs over each series (15 Dec 2026): seasons of days by channel (and in the subtotal rows by day), the
# factors chosen by the grid, the intervals of smoothing; a season of 52 weeks over 12 is refused by both
@case({"measures": ["orders", "f1", "f2"], "by": ["day", "channel"], "as_of": "2026-03-10", "period": ["2026-01-12", "2026-03-15"], "subtotals": True,
       "formulas": {"f1": "forecast(orders, 5, winters, 0.3, 0.1, 0.2)", "f2": "forecast_high(revenue, 4, winters, auto, 0.8)"}})
@case({"measures": ["f1", "f2", "f3"], "by": ["week", "country"], "as_of": "2026-04-02", "period": "last 12 weeks",
       "formulas": {"f1": "forecast(aov, 2, holt, auto)", "f2": "forecast_low(orders, 3, smooth, auto, 0.9)", "f3": "forecast(buyers, 2, winters_mul, 0.2, 0.2, 0.2)"}})
@case({"measures": ["f1"], "by": ["day"], "as_of": "2026-02-20", "period": ["2026-01-05", "2026-03-01"], "totals": True,
       "formulas": {"f1": "forecast_low(revenue, 9, winters, 0.4, 0.3, 0.2) + forecast(revenue, 9, winters_mul, 0.4, 0.3, 0.2)"}})
# cheap forecasts and the damped trend (15 Dec 2026): the benchmarks with their intervals, the lines, theta, Croston,
# by channel and in subtotal rows by day; a season of 7 days, the line with seasons over two of them
@case({"measures": ["orders", "f1", "f2", "f3"], "by": ["day", "channel"], "as_of": "2026-03-10", "period": ["2026-01-12", "2026-03-15"], "subtotals": True,
       "formulas": {"f1": "forecast_low(orders, 5, snaive) + forecast_high(orders, 5, drift)", "f2": "forecast_high(revenue, 4, linear_season, 0.8)",
                    "f3": "forecast(orders, 3, croston_sba, 0.2) - forecast(orders, 3, naive)"}})
@case({"measures": ["f1", "f2", "f3"], "by": ["week", "country"], "as_of": "2026-04-02", "period": "last 12 weeks",
       "formulas": {"f1": "forecast_low(revenue, 2, log_linear, 0.9)", "f2": "forecast_high(aov, 3, theta, auto)",
                    "f3": "forecast_low(buyers, 2, damped, 0.4, 0.3, 0.85) + forecast(buyers, 2, damped, auto)"}})
# backtests (15 Dec 2026): the last periods before the first one forecast held out, by channel, beside a forecast
@case({"measures": ["orders", "f1", "f2", "f3"], "by": ["week", "channel"], "as_of": "2026-04-02", "period": "last 12 weeks",
       "formulas": {"f1": "backtest_mase(orders, 3, drift)", "f2": "backtest_mape(revenue, 2, holt, auto)", "f3": "forecast(orders, 2, holt, auto) + backtest_mae(orders, 2, naive)"}})
# the method chosen for each series (16 Dec 2026): by day every candidate runs (three weeks before the days held out), by
# week the seasonal ones leave (52 weeks), with totals and beside a forecast of a method named
@case({"measures": ["orders", "f1", "f2"], "by": ["day", "channel"], "as_of": "2026-03-20", "period": ["2026-02-10", "2026-03-20"],
       "formulas": {"f1": "forecast(orders, 3, auto)", "f2": "forecast_low(revenue, 2, auto, 0.9)"}})
@case({"measures": ["f1", "f2"], "by": ["week", "country"], "as_of": "2026-04-02", "period": "last 12 weeks", "totals": True,
       "formulas": {"f1": "forecast_high(buyers, 3, auto)", "f2": "forecast(aov, 8, auto) - forecast(aov, 8, drift)"}})
# searched (22 Dec 2026): Croston's two factors, folds, the smoothing methods in the race by day (winters among them) and week
@case({"measures": ["f1", "f2", "f3"], "by": ["day", "channel"], "as_of": "2026-03-20", "period": ["2026-02-10", "2026-03-20"],
       "formulas": {"f1": "forecast(orders, 2, croston, auto)", "f2": "backtest_mase(revenue, 3, holt, auto, folds, 4)",
                    "f3": "forecast(orders, 3, auto, smoothing)"}})
@case({"measures": ["f1", "f2", "f3"], "by": ["week", "country"], "as_of": "2026-04-02", "period": "last 12 weeks", "totals": True,
       "formulas": {"f1": "forecast_high(buyers, 3, auto, smoothing, 0.9)", "f2": "backtest_mape(aov, 2, croston_sba, auto, folds, 5)",
                    "f3": "backtest_mae(orders, 1, naive, folds, 11) - forecast(orders, 2, croston_sba, auto)"}})
# a season found in each series (22 Dec 2026): by day, by week, by a year's half held out
@case({"measures": ["f1", "f2", "f3"], "by": ["day", "channel"], "as_of": "2026-03-20", "period": ["2026-02-10", "2026-03-20"],
       "formulas": {"f1": "forecast(orders, 9, winters, auto, season, auto)", "f2": "forecast_low(revenue, 3, snaive, season, auto, 0.9)",
                    "f3": "forecast_high(orders, 4, linear_season, season, auto) - backtest_mae(orders, 2, snaive, season, auto, folds, 2)"}})
@case({"measures": ["f1", "f2"], "by": ["week", "country"], "as_of": "2026-04-02", "period": "last 12 weeks", "totals": True,
       "formulas": {"f1": "forecast(buyers, 3, winters_mul, 0.3, 0.2, 0.2, season, auto)", "f2": "forecast_high(aov, 2, winters, 0.3, 0.2, 0.2, season, auto)"}})
# the bounds of the multiplicative seasons, past the first season ahead and with a length found (22 Dec 2026)
@case({"measures": ["f1", "f2"], "by": ["day"], "as_of": "2026-03-20", "period": ["2026-02-10", "2026-03-20"],
       "formulas": {"f1": "forecast_low(revenue, 16, winters_mul, 0.3, 0.2, 0.2)", "f2": "forecast_high(orders, 5, winters_mul, auto, season, auto, 0.8)"}})
# a key both in `by` and in the order of its own subtotal: SQL Server refused a column named twice in ORDER BY (error 169)
@case({"measures": ["any_buy.bought"], "by": ["cohort_retail_month", "acq_up", "month"], "as_of": "2026-01-11", "totals": True, "fill": False,
       "subtotals": ["acq_up"]})
@case({"measures": ["median_aov"], "by": ["week", "acq_up", "month"], "as_of": "2026-01-11", "totals": True, "fill": False, "subtotals": ["acq_up"]})
# a count of another anchor whose inner answer is empty (a state read on the day before its data starts): the nested
# part's row holds that empty value, which is not a missing row, so it is not 0
@case({"measures": ["closing_tickets@anchor(signup)"], "by": ["acq_up"], "as_of": "2026-01-11", "cohort": "last 7 days", "totals": True, "fill": False})
# a state of another anchor by month: the month after as_of, which the inner answer has no row for, is empty, not 0
@case({"measures": ["subscribed@anchor(signup)", "orders"], "by": ["month"], "as_of": "2026-01-11", "cohort": "last 7 days"})
# a window and @ignore(period) of another anchor: its inner statement's rows were those of the same measure without them
# (here the cohorts of `period` old enough), so a group it had a value for but no such row read 0 (ORGANIC 0, not 51)
@case({"measures": ["orders", "orders_d30_each@to_date(year)@anchor(first_order)"], "by": ["acq_up"], "as_of": "2026-02-26",
       "period": ["2026-01-28", "2026-04-27"], "anchor": "signup", "fill": False})
@case({"measures": ["orders", "orders@D30@to_date(year)@anchor(first_order)", "new_customers@D30@ignore(period)@anchor(first_order)"],
       "by": ["acq_up", "month"], "as_of": "2026-02-26", "period": ["2026-01-28", "2026-04-27"], "anchor": "signup", "totals": True})
# a state of another anchor shifted before its data starts: a key the inner answer has no row for is empty there, not 0
# (the share was 0.0; with `having` on it, 3 rows against 1)
@case({"measures": ["aov@last(7, day)", "avg_subscriptions@anchor(signup)@share(shift(-1, quarter))"], "by": ["acq_up"], "as_of": "2026-01-11",
       "cohort": "last 7 days", "totals": True, "fill": False})
@case({"measures": ["subscription_days@anchor(signup)@share(shift(-1, quarter))", "avg_subscriptions@anchor(first_order)"], "by": ["acq_up"],
       "as_of": "2026-01-11", "cohort": "last 7 days", "having": {"subscription_days@anchor(signup)@share(shift(-1, quarter))": {"not": [5]}}})
# a state read over days, shifted forward past as_of: `average` divides by the days known (the reference divided by those of
# the whole moved period), and a value counted once a day is in the cohort of the days read (it was in none)
@case({"measures": ["avg_subscriptions@no_whales@shift(2, month)", "customer_days@shift(2, retail_week)", "earned@shift(2, week)"], "by": ["cohort_month", "month"],
       "as_of": "2026-02-20", "totals": True})
# ... and a row whose first day finds no day there (30 January a month ahead, 1 February 2024 two retail years ahead) starts on
# the day after its eve's: after as_of, so its states are empty (the reference read them on as_of)
@case({"measures": ["mrr@shift(1, month)", "avg_subscriptions@shift(1, month)", "closing_tickets@shift(1, month)"], "by": ["week"], "as_of": "2026-02-28",
       "period": ["2026-01-29", "2026-02-10"]})
@case({"measures": ["balance@shift(2, retail_year)", "tickets_opened@shift(2, retail_year)"], "by": ["month"], "as_of": "2026-01-31"})
# a condition over a zoned column (hour(event_time) in New York) and the hours, days and funnel of the zoned events: the
# reference read the model's conversion over values it had converted already (hidden while the zone was the machine's)
@case({"measures": ["tz_evening", "tz_events", "tz_cart.carted"], "by": ["tz_hour", "day"], "as_of": "2026-03-10", "period": ["2026-03-07", "2026-03-09"],
       "filters": {"acq_agencies__agency": ["Northwind"]}, "fill": False})
# the only row a total (no link to department): SQL Server folded the window's order by its NULL keys (error 5308)
@case({"measures": ["aov"], "by": ["month", "acq_up"], "as_of": "2026-01-11", "filters": {"and": [{"department": ["kids"]}]}, "totals": True, "fill": False,
       "subtotals": True, "limit": 1})
# a state at midnight filtered by a dimension of a state whose spans start on a DATE: SQL Server takes no minutes from a
# DATE (error 9810)
@case({"measures": ["ticket_midnights@delta(1, retail_year)"], "by": [], "as_of": "2026-04-09", "filters": {"tier_then": ["entry"]},
       "period": "last quarter"})
# a rank among the rows of every level, with the totals row only: ranked after `limit` had cut the rows (DE's May 1st of
# its 5 rows left, 5th of all), sorted by the value it ranks by; the totals row ranked with the rows of an empty country
@case({"measures": ["orders", "f1"], "by": ["country", "month"], "as_of": "2026-04-01", "totals": True, "formulas": {"f1": "rank(orders, country, all_levels)"},
       "sort": ["month", "desc"], "limit": 5})
@case({"measures": ["orders", "f1"], "by": ["country"], "as_of": "2026-04-01", "totals": True, "formulas": {"f1": "rank(orders, all_levels)"},
       "sort": ["f1", "asc"], "limit": 2})
@case({"measures": ["orders", "f1"], "by": ["country", "month", "channel"], "as_of": "2026-04-01", "subtotals": ["month"], "totals": True,
       "formulas": {"f1": "rank(orders, country, all_levels)"}, "having": {"f1": {"lt": 3}}, "limit": 4})
# a rank over every row of the answer, in the subtotal rows over the rows of their level, and a plain rank by a date alone
@case({"measures": ["orders", "f1", "f2"], "by": ["month", "country"], "as_of": "2026-04-01", "subtotals": True, "totals": True,
       "formulas": {"f1": "rank(orders, all)", "f2": "rank(orders)"}})
@case({"measures": ["orders", "f1", "f2"], "by": ["month"], "as_of": "2026-04-01", "totals": True, "formulas": {"f1": "rank(orders)", "f2": "rank(-orders, all)"}})
@case({"measures": ["orders", "f1"], "by": ["month", "country"], "as_of": "2026-04-01", "totals": True, "formulas": {"f1": "rank(orders, all, all_levels)"}})
# a state read on days with `cohort` or by a cohort key counted every day of a piece that ended after the anchor, the days
# before it too (17 ticket-days without a calendar key, 4 by day): the cohort's days are those from the anchor on
@case({"measures": ["ticket_days", "subscription_days", "avg_subscriptions", "subscribed", "customer_days", "orders"], "by": [], "as_of": "2026-05-01",
       "cohort": ["2026-04-01", "2026-04-07"], "period": ["2026-03-25", "2026-04-03"]})
@case({"measures": ["ticket_days", "subscription_days@shift(-1, month)", "earned@shift(1, week)", "de_days", "ticket_days@total(cohort_week)"],
       "by": ["cohort_week", "month"], "as_of": "2026-04-20"})
# a sum or a count without rows in a row after as_of is empty with `period` or without (one
# rule): without one, new customers and spend were 0 in the April rows that orders made as of 6 March, and a nested
# sum 0 in the weeks after it
@case({"measures": ["orders", "new_customers", "spend", "arpu_each"], "by": ["month", "cohort_month"], "as_of": "2026-03-06"})
@case({"measures": ["orders", "tips_day", "aov_week", "revenue@refunded", "events_n"], "by": ["week"], "as_of": "2026-03-06", "fill": False})
# `having` not 0 on a difference of two fractions: avg_order and median_aov of the two orders of a row are one number,
# and their difference 0 on Oracle and SQL Server, 1.4e-14 on PostgreSQL and Trino, either on DuckDB from run to run
# (43 rows or 44). The strategy no longer compares such a difference with 0; rounded, every database drops the row
@case({"measures": ["any_buy.bought", "f1@paid"], "by": ["currency", "segment", "stage_retail_month"], "as_of": "2026-01-24",
       "period": ["2026-02-25", "2026-04-11"], "totals": True, "fill": False, "formulas": {"f1": "round(avg_order - median_aov, 9)"},
       "having": {"any_buy.bought": {"not": [0]}, "f1@paid": {"not": [0]}}, "subtotals": True})
# a dimension that is not text (an hour) as a key of an inner statement with no rows (no link to it): the empty part's key
# was typed as text, "UNION types bigint and text cannot be matched" on PostgreSQL and Trino, '0' for 0 on DuckDB
@case({"measures": ["tz_events", "aov_week", "retention@anchor(signup)"], "by": ["tz_hour"], "as_of": "2026-03-17", "period": ["2026-02-13", "2026-03-03"]})
# the current side of @delta of a nested measure counted by an inner statement (per several keys, over a formula) read
# its rows after as_of, where the shifted side reads its moved rows up to it: 1138.3 against -116.7 (11 Dec 2026)
@case({"measures": ["country_day_revenue@delta(1, retail_week)"], "by": [], "as_of": "2026-01-11"})
@case({"measures": ["country_day_revenue", "country_day_revenue@shift(1, retail_week)", "country_day_revenue@relative_change(1, retail_week)"], "by": ["month"],
       "as_of": "2026-02-10", "cohort": ["2026-01-01", "2026-02-20"]})
@case({"measures": ["avg_aov@delta(1, retail_week)"], "by": ["orders_not_vip", "stage_month", "acq_agencies__agency"], "as_of": "2026-02-20",
       "period": ["2026-04-29", "2026-05-30"], "anchor": "signup", "sample": 0.5, "subtotals": ["orders_not_vip"]})
# a trim of the top countries under @de: both sides of the join to the trim's keys hold the one country, SQL Server
# folded the equality to constants and its HASH hint left no plan (error 8622)
@case({"measures": ["subscription_age@de@big_spender@top_country_out", "f1@de"], "by": [], "as_of": "2026-01-11", "cohort": "last 7 days",
       "sample": 0.25, "formulas": {"f1": "any_buy.hours@share(period_busy) / nullif(any_buy.bought, 0)"}, "sort": ["f1@de", "asc"], "limit": 1})
# a limit with a cohort: pg_duckdb lost its scan of a table read twice under LIMIT ("pgduckdb_postgres_scan does not
# exist"); the order and limit are put around the statement (dialect_postgres._limit_outside)
@case({"measures": ["aov@last(7, day)"], "by": ["cohort_month"], "as_of": "2026-01-11", "cohort": "last 7 days", "fill": False, "limit": 1})
# a robust anomaly next to a nested measure, with totals: its pairs read the answer's rows twice, and ClickHouse, which
# plans a CTE again at every reading, passed its limit of optimizations (error 572); each row's value is given to the
# places after it, the answer's rows read once
@case({"measures": ["any_buy.bought@share(paid)", "guarded_median@share(paid)", "ticket_days", "f1@big_spender"], "by": ["month", "paid_orders_d7"],
       "as_of": "2026-01-11", "period": "last 7 days", "cohort": "last 7 days", "anchor": "signup", "totals": True,
       "formulas": {"f1": "anomaly(orders, 5, 2.3, mad)"}})
# a nested measure with totals and subtotals: on Oracle each level's statement repeated the inner statement's CTEs (21
# copies), 14-38 s; every CTE once in one WITH (dialect_names.shared_ctes), 0.04 s. On SQL Server 31.8 s: the answer's
# keys joined to the parts by nested loops, a filter on a renamed key, a window's place or a flag of total rows taken
# for a filter on a value (dialect_mssql_hash._key), 1.6 s (Q, 12 Dec 2026)
@case({"measures": ["median_aov@capped@aov_band@share(paid)"], "by": ["period_country_buyers", "visit_refunds"], "as_of": "2026-02-28", "anchor": "signup",
       "totals": True, "fill": False, "subtotals": True, "sort": "median_aov@capped@aov_band@share(paid)", "limit": 1, "guards": False})
# pg_duckdb and `limit`, by nothing (found 12 Dec 2026; dialect_postgres._limit_outside)
@case({"measures": ["guarded_arpu@to_date(month)", "max_channel_spend@usd_big@known_no_whales@to_date(week)"], "by": [], "as_of": "2026-01-17",
       "period": ["2026-04-04", "2026-05-21"], "cohort": ["2026-03-25", "2026-05-17"], "limit": 6})
# the ends of interval rows under @by that drops the hour of an axis, next to measures that make the rows: not broken
# down by the hour, so the value of the whole in every row (the reference refused it until 11 Dec 2026, the engine answered)
@case({"measures": ["tickets_closed@by(country)", "campaigns_used@was_big", "strict_cart.minutes", "arppu"], "by": ["account_day", "account_hour"],
       "as_of": "2026-04-13", "period": ["2026-03-10", "2026-05-29"], "cohort": ["2026-01-22", "2026-02-02"], "anchor": "signup",
       "sort": ["account_day", "desc"]})
@case({"measures": ["tickets_closed@by(country)", "ended_subscriptions@total(account_hour)", "orders"], "by": ["country", "account_hour"], "as_of": "2026-04-13"})
# a filter on a key of an axis (12 Dec 2026): a range of weeks, values of days, hours (of the moments rows end, too); a
# fact without the entity is empty (NO_LINK), @ignore lifts it, a shift keeps a row's place; a state is refused
@case({"measures": ["orders", "spend", "orders@ignore(account_week)", "revenue@shift(-1, month)", "buyers@D7"], "by": ["country"], "as_of": "2026-04-30",
       "filters": {"account_week": {"between": [-3, 0]}}})
@case({"measures": ["carts", "tickets_closed", "tickets_opened", "ended_subscriptions"], "by": ["account_hour"], "as_of": "2026-04-30",
       "period": ["2026-02-01", "2026-03-31"], "filters": {"account_hour": {"between": [-500, 2000]}, "account_day": {"not": [0]}}})
@case({"measures": ["new_customers", "orders@life(0, 2)", "median_customer", "purchase.bought"], "by": ["cohort_month", "account_week"], "as_of": "2026-04-30",
       "filters": {"account_week": [-1, 0, 2]}, "totals": True})
@case({"measures": ["subscribers", "orders"], "by": ["month"], "as_of": "2026-04-30", "filters": {"account_day": {"gt": 3}}})
# a window over a life window of another anchor (an inner statement): it ends on every row of the answer, the weeks `fill`
# adds too (the inner statement made no rows there, no cohort day being in `period`: 0, not the Dec signups' 2371.68)
@case({"measures": ["revenue@D14@last(1, quarter)@anchor(signup)", "spent_each@D14@last(1, quarter)@anchor(signup)"], "by": ["cohort_retail_month", "week"],
       "as_of": "2026-04-15", "period": ["2026-01-26", "2026-03-11"], "cohort": "last year"})
# a state by an axis key (15 Dec 2026): read on each entity's own days of each step since its sign-up, counted once the
# step is lived by as_of; a period that cuts a week, a filter on the axis, a cohort key, a trim ranked per step
@case({"measures": ["subscribers", "subscribers_at_start", "subscribed", "subscription_days", "avg_subscriptions", "orders"],
       "by": ["cohort_month", "account_week"], "as_of": "2026-04-30", "period": ["2026-02-04", "2026-03-15"], "filters": {"account_week": {"between": [-2, 5]}}})
@case({"measures": ["mrr", "aov@no_top_mrr"], "by": ["account_day", "country"], "as_of": "2026-03-20", "filters": {"account_day": {"between": [-3, 20]}},
       "timezone": "Pacific/Auckland", "sample": 0.7})
# a state that ignores the filter on an axis key makes no rows (its @ignore changes the request); the rows would come
# from it without @ignore, under the filter: refused by both, as a state under @total of an axis key in `by` (the
# reference answered)
@case({"measures": ["subscribed@D14@ignore(account_week)"], "by": ["cohort_month"], "as_of": "2026-01-20", "filters": {"account_week": {"between": [-4, 3]}},
       "timezone": "America/New_York", "sample": 0.7, "fill": False, "having": {"subscribed@D14@ignore(account_week)": {"empty": True}}})
@case({"measures": ["subscribed@D14@ignore(account_week)", "orders"], "by": ["cohort_month"], "as_of": "2026-01-20", "filters": {"account_week": {"between": [-4, 3]}}})
# @ignore of an axis key in a request's formula (the check of formulas took no axis key, found by the drawn requests)
@case({"measures": ["orders", "f1"], "by": ["country"], "as_of": "2026-04-30", "filters": {"account_week": {"between": [-2, 3]}},
       "formulas": {"f1": "orders@ignore(account_week) - orders"}})
# elapsed hours (15 Dec 2026): an instant of events_tz and the sign-up's wall clock in New York, across 8 March, when
# the clocks went forward there; the read: ended of a ticket (two wall clocks) next to it; a funnel's window on instants
@case({"measures": ["tz_events", "tz_viewers"], "by": ["account_hour", "country"], "as_of": "2026-04-30", "period": ["2026-03-01", "2026-03-31"],
       "filters": {"account_hour": {"between": [-50, 2000]}}, "fill": False})
@case({"measures": ["tickets_closed", "tz_events", "tz_cart.carted", "tz_cart.minutes"], "by": ["account_day", "account_hour"], "as_of": "2026-03-20",
       "period": ["2026-03-01", "2026-03-20"], "fill": False})
# the request's zone over the model's (12 Dec 2026): the days, hours and period of events_tz in Kolkata (+05:30), by hour;
# a funnel's step over it, a life window and a state next to it (until 14 Dec 2026 the funnel itself, `tz_cart`, which both
# refuse: the request checked nothing)
@case({"measures": ["tz_events", "tz_viewers", "tz_evening", "tz_cart.carted", "orders@D7", "subscribers"], "by": ["tz_hour"], "as_of": "2026-04-30",
       "period": ["2026-03-01", "2026-03-31"], "timezone": "Asia/Kolkata"})
@case({"measures": ["tz_events", "orders"], "by": ["week", "account_day"], "as_of": "2026-03-20", "timezone": "Pacific/Auckland", "fill": False})
# a condition on a dimension through a bridge and one of a state, on states read on one day and on several, by the
# bridge's dimension, under a request's `or` and in a modifier's `where`: the state's dimension read on each day read (W, 12 Dec 2026);
# and a modifier on a dimension of a state alone (the reference read it at the row's start)
@case({"measures": ["subscribers", "subscription_days", "mrr_high", "ended_subscriptions"], "by": ["segment", "month"], "as_of": "2026-03-24",
       "period": ["2026-01-06", "2026-05-30"], "filters": {"or": [{"segment": ["b2b"], "wallet_then": ["high"]}, {"country": ["DE"]}]}})
@case({"measures": ["subscribed@b2b_or_low", "mrr@b2b_or_low", "subscription_days@low_wallet@last(7, day)", "ended_subscriptions@low_wallet", "orders@b2b_or_low"], "by": ["segment"],
       "as_of": "2026-03-24", "period": ["2026-02-01", "2026-03-24"], "totals": True})
# a measure over every cohort by a step of life (@total(cohort_month)) adds up the cohorts that have lived the step, each
# judged in the cell of its own cohort (12 Dec 2026: the engine and the reference both gave 0 until the youngest cohort
# up to as_of had lived it, so in every row here): an event, a state, a measure of another anchor (its inner statement
# has no cohort key: the keys left out go with it), nested ones, a week inside a month, with a filter and a share
@case({"measures": ["revenue", "revenue@total(cohort_month)", "mrr@total(cohort_month)", "revenue@anchor(signup)@total(cohort_month)", "median_aov@total(cohort_month)",
                    "median_customer@by(life_month)"], "by": ["cohort_month", "life_month"], "as_of": "2026-05-09"})
@case({"measures": ["revenue@total(cohort_week)", "orders@anchor(signup)@total(cohort_week, cohort_month)", "arpu_each@total(cohort_week)", "sh"],
       "by": ["cohort_week", "cohort_month", "country", "life_fortnight"], "as_of": "2026-05-09", "cohort": ["2026-01-15", "2026-03-20"],
       "filters": {"country": ["DE", "US"]}, "formulas": {"sh": "revenue / revenue@total(cohort_week, cohort_month)"}})
# two grains of one date are filled with the pairs of periods a day makes, not every period of one with every period of
# the other (12 Dec 2026: the week of 2 February was a row of January, with 0); the row's date and the cohort date are
# still crossed; more than 100 pairs are read from counted days; periods of the retail and the fiscal calendar
@case({"measures": ["orders", "revenue@paid"], "by": ["day", "week", "month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-05-09"})
@case({"measures": ["orders", "new_customers", "revenue@D7"], "by": ["month", "cohort_month", "cohort_week", "week"], "period": ["2026-02-01", "2026-03-10"],
       "cohort": ["2026-01-20", "2026-02-10"], "as_of": "2026-05-09"})
@case({"measures": ["revenue", "spend"], "by": ["retail_month", "fiscal_quarter", "week"], "period": ["2026-01-01", "2026-06-30"], "as_of": "2026-05-09", "totals": True})
@case({"measures": ["new_customers", "arpu@D30"], "by": ["cohort_day", "cohort_week", "cohort_month"], "cohort": ["2026-01-01", "2026-04-30"], "as_of": "2026-05-09"})
# a period wholly after as_of leaves a whole-period shift no day, though the fiscal quarter it lies in starts before
# as_of (15 Dec 2026: 76 rows of the quarter before, the reference 0)
@case({"measures": ["tickets_closed@parallel(-1, fiscal_quarter)", "tickets_closed"], "by": [], "as_of": "2026-02-23", "period": ["2026-03-10", "2026-03-30"]})
# the flows of a cohort: the opening's cohort decided on its eve, the rows held on the anchor day among the starts
# (SEMANTICS section 10, 16 Dec 2026), by day, by cohort, with a stage, as of a day inside the period
@case({"measures": ["open_tickets_before", "tickets_opened", "tickets_closed", "open_tickets"], "by": ["day"], "cohort": ["2026-03-01", "2026-03-31"],
       "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-20"})
@case({"measures": ["subscribers_at_start", "new_subscriptions", "ended_subscriptions", "subscribers", "tickets_opened@paid"],
       "by": ["cohort_week", "stage_month"], "period": ["2026-02-10", "2026-04-05"], "as_of": "2026-04-30"})
@case({"measures": ["tickets_opened@shift(-1, month)", "tickets_opened@last(7, day)", "new_subscriptions@D7", "price_starts"], "by": ["week"],
       "cohort": "last 2 months", "as_of": "2026-03-20", "totals": True})
# a trim ranked by a state by the hour of the day, and under a filter on the hour: the state's day is on hour 0
@case({"measures": ["carts@no_top_mrr", "carts", "orders@no_top_mrr"], "by": ["hour_of_day"], "as_of": "2026-05-11"})
@case({"measures": ["carts@no_top_mrr", "carts"], "by": ["month"], "filters": {"hour_of_day": [0, 9, 20]}, "as_of": "2026-05-11"})
# moved back by whole periods, the rows of the days after as_of in its month carry their cohort there: a cohort week
# that starts after as_of is empty as any row after it (it showed the 77 orders of the cohort a month before)
@case({"measures": ["slowest_cart@vip"], "by": [], "as_of": "2026-03-11", "filters": {"month_of_year": {"in": [2]}, "day_of_week": {"between": [3, 6]}}})
@case({"measures": ["orders@parallel(-1, month)"], "by": ["cohort_week"], "as_of": "2026-03-20", "period": ["2026-03-04", "2026-03-04"]})
# found by mutation testing (16 Dec 2026, docs/design/mutations.md): mutations of the engine that the drawn requests of a
# quick run did not tell from the code. `gt` and `lt` at amounts the data has: `gt` read as at least survived
@case({"measures": ["revenue", "orders"], "by": ["month"], "as_of": "2026-04-30", "filters": {"amount": {"gt": 50, "lt": 150}}})
# complete(x) in the row whose last cohort day is exactly the last one old enough (31 January as of 1 March for D30)
@case({"measures": ["new_customers@D30", "f1"], "by": ["cohort_month"], "as_of": "2026-03-01", "formulas": {"f1": "complete(new_customers@D30)"}})
# lived(x, w): the share of the cohort counted by w that lived x's life window, written out as w with the window over w
# without life windows (the formula new_customers@D30 / nullif(new_customers, 0) it replaces); w with a window of its own
@case({"measures": ["arpu@D30", "f1", "f2", "f3"], "by": ["cohort_month"], "as_of": "2026-03-20",
       "formulas": {"f1": "lived(arpu@D30, new_customers)", "f2": "lived(arpu@D30, new_customers@D30)",
                    "f3": "lived(arpu@D30, new_customers) * arpu@D30"}})
@case({"measures": ["new_customers", "f1"], "by": ["cohort_month", "cohort_week"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-03-20",
       "formulas": {"f1": "lived(new_customers@D30, new_customers)"}})
# dormant rows of the lifecycle (22 Dec 2026): a filter on the lifecycle key that lets `dormant` through makes the fact's
# rows carry a row per dormant entity and period (the entity in its columns, every other column empty: counts count them,
# a sum is empty). The first week has none (0 with fill); a period cut by `period` keeps the rows of its month
@case({"measures": ["buyers", "orders", "revenue"], "by": ["week", "lifecycle_week"], "period": ["2026-03-02", "2026-03-29"], "as_of": "2026-04-30",
       "filters": {"lifecycle_week": {"in": ["returning", "dormant"]}}, "fill": False})
@case({"measures": ["buyers", "revenue"], "by": ["month", "lifecycle_month"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-02-20",
       "filters": {"lifecycle_month": ["new", "returning", "resurrecting", "dormant"]}})
@case({"measures": ["buyers", "orders", "revenue"], "by": ["month", "lifecycle_month"], "period": ["2026-03-05", "2026-03-25"], "as_of": "2026-04-30",
       "filters": {"lifecycle_month": {"in": ["returning", "dormant"]}}, "totals": True, "subtotals": True})
@case({"measures": ["buyers", "buyers@total(lifecycle_month)", "revenue"], "by": ["month", "lifecycle_month"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-30",
       "filters": {"lifecycle_month": {"in": ["returning", "dormant"]}}, "subtotals": True})
@case({"measures": ["buyers", "revenue"], "by": ["month", "lifecycle_month", "country"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-30",
       "filters": {"lifecycle_month": "dormant", "country": "DE"}})
@case({"measures": ["buyers", "revenue"], "by": ["month", "lifecycle_month"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-30",
       "filters": {"lifecycle_month": "dormant", "status": "refunded"}})
@case({"measures": ["buyers"], "by": ["lifecycle_month"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-30",
       "filters": {"lifecycle_month": "dormant"}})      # refused: dormant needs its period key in by
@case({"measures": ["buyers", "revenue"], "by": ["week", "lifecycle_week"], "period": ["2026-03-02", "2026-03-29"], "as_of": "2026-04-30",
       "filters": {"lifecycle_week": {"not": ["new"]}}})     # dormant admitted: returning, resurrecting, dormant (and rows without a cohort)
@case({"measures": ["buyers", "revenue"], "by": ["week", "lifecycle_week"], "period": ["2026-03-02", "2026-03-29"], "as_of": "2026-04-30",
       "filters": {"lifecycle_week": {"not": ["dormant"]}}})      # dormant not admitted: the rows of the fact, no dormant row
@case({"measures": ["buyers@shift(-1, month)", "buyers", "buyers@D30"], "by": ["month", "lifecycle_month"], "period": ["2026-02-01", "2026-04-30"], "as_of": "2026-04-30",
       "filters": {"lifecycle_month": {"in": ["returning", "dormant"]}}})
@case({"measures": ["buyers", "orders", "revenue"], "by": ["month", "lifecycle_month"], "period": ["2026-02-01", "2026-04-30"], "as_of": "2026-03-01",
       "filters": {"lifecycle_month": "dormant"}, "fill": False})       # as_of on the first day of a period: March has its dormant rows
@case({"measures": ["tips", "tip_share", "tips_each", "revenue"], "by": ["tip_band", "month"], "as_of": "2026-05-01", "totals": True})      # codes of missing answers
@case({"measures": ["tips", "orders"], "by": ["country"], "filters": {"tip_band": ["low"]}, "as_of": "2026-05-01", "period": ["2026-02-01", "2026-03-31"]})
@case({"measures": ["subscribers"], "by": ["month"], "filters": {"lifecycle_month": "returning"}, "as_of": "2026-04-30"})     # a fact of intervals: a lifecycle filter is refused too
@case({"measures": ["carts", "later_steps"], "by": ["place_before", "step_before"], "as_of": "2026-03-20"})       # the number of the row before
@case({"measures": ["carts", "revenue"], "by": ["closed_with", "last_done"], "as_of": "2026-03-10", "totals": True})       # the last row of a group as it is, empty too
# the rows of an answer whose only measure is of whole periods and keeps fewer keys are those of whole periods too (the reference took those of a shift:
# 12 pairs for 14), so by a step of life there are none to take: refused by both, and counted beside a measure broken down by it; 31 Dec 2026
@case({"measures": ["orders@parallel(-1, month)@by(country)"], "by": ["country", "channel"], "as_of": "2026-03-10"})
@case({"measures": ["orders@parallel(1, week)@by(country)"], "by": ["life_month"], "as_of": "2026-03-10"})
@case({"measures": ["orders@parallel(1, week)@by(country)", "orders"], "by": ["life_month", "country"], "as_of": "2026-03-10"})
def test_engine_agrees_with_reference(dirty, dirty_backend, data, req):
    became = compare(dirty, dirty_backend, data, req)
    if {"hour", "minute"} & {*req.get("by", [])}:
        event(f"a key of the clock: {became}")


# measures a window goes with: no life window or trim inside
WINDOWED = [m for m in DRAWN if not _refused(f"{m}@last(7, day)")]


@st.composite
def window_requests(draw):
    """Requests where every measure has a window, so that windows are not crowded out by the rest of the strategy."""
    req = without_formula(draw(requests()))
    refs = []
    for _ in range(draw(st.integers(1, 3))):
        mods = draw(st.lists(st.sampled_from(FILTERS + SHIFTS + SCOPES + LIVES + TRIMS), max_size=2))   # a window over cohort days, trimmed
        refs.append("@".join([draw(st.sampled_from(WINDOWED)), *mods, draw(st.sampled_from(WINDOWS))]))
    req["measures"] = list(dict.fromkeys(refs))
    return sort_kept(req)


@st.composite
def triangle_requests(draw):
    """Requests broken down by a step of life, mostly next to a cohort: the cohort triangle and its neighbours."""
    req = without_formula(draw(requests()))
    refs = []
    for _ in range(draw(st.integers(1, 3))):       # no windows (refused with a life breakdown), fewer stacked modifiers
        mods = draw(st.lists(st.sampled_from(FILTERS + LIVES + TRIMS + SHIFTS + SCOPES + ANCHORS), max_size=2))
        refs.append("@".join([draw(st.sampled_from(DRAWN)), *mods]))
    req["measures"] = refs
    req["as_of"] = str(START + dt.timedelta(days=draw(st.integers(40, DAYS + 30))))
    life = draw(st.sampled_from(LIFE))
    others = draw(st.lists(st.sampled_from(["cohort_month", "cohort_week", "cohort_month", "month", "acq_channel", "country"]),
                           max_size=1))
    req["by"] = list(dict.fromkeys([*others, life] if draw(st.booleans()) else [life, *others]))
    if draw(st.integers(0, 2)) == 0:
        req["measures"] = [*req["measures"][:3], draw(st.sampled_from([f"new_customers@total({life})", "retention", "arpu"]))]
    req["measures"] = list(dict.fromkeys(req["measures"]))
    if draw(st.integers(0, 2)) == 0:               # the survival curve and the projection of the triangle's cells not lived
        a = draw(st.sampled_from(["buyers", "orders", "subscribers", "revenue", "buyers@paid", "subscribers@no_top_mrr"]))
        shape = draw(st.sampled_from(["survival({a})", "survival({a}, new_customers)", "projected({a})", "projected({a}) / nullif(projected(new_customers), 0)",
                                      "survival_low({a}, new_customers)", "survival_high({a}, 0.8)", "projected_low({a})", "projected_high({a}, 0.99)",
                                      "projected({a}, tail, 3)", "projected_high({a}, tail, 2, 0.9)", "projected({a}) - buyers"]))
        req["formulas"] = {"f1": shape.format(a=a)}
        req["measures"] = [*req["measures"][:2], "f1"]
        if draw(st.integers(0, 5)) != 2:           # not 0: Hypothesis favours the ends of a range; over the cohorts of a cohort key, which the breakdown must have, by days or steps that add up
            req["by"] = [draw(st.sampled_from(["cohort_month", "cohort_week"])), draw(st.sampled_from([x for x in LIFE if x != "life_classic"])),
                         *draw(st.lists(st.sampled_from(["country", "acq_channel"]), max_size=1))]
            if draw(st.booleans()):
                req["by"].reverse()
    if not req["by"]:
        req.pop("totals", None)
    if "subtotals" in req:                         # the breakdown was drawn again: the subtotal of its first dimension
        req["subtotals"] = req["by"][:1] if len(req["by"]) > 1 else False
    return sort_kept(req)


# the falls of a counter counted in a CTE another statement writes (the big run of 23 Dec 2026)
@case({"measures": ["climb@anchor(signup)", "sum_country@no_frequent", "f1"], "by": ["cohort_month", "life_fortnight", "country"], "as_of": "2026-04-12",
       "having": {"bought_week@cheap_d30": {"between": [0.2505, 20.5]}}, "formulas": {"f1": "projected(orders) / nullif(projected(new_customers), 0)"}})
@sharded(triangle_requests)
# the Kaplan-Meier curve over the cohorts that lived each step (by channel: a curve each), of a state; the cells not
# lived projected, by brackets (from the first bracket), with every other measure empty there
@case({"measures": ["buyers", "f1"], "by": ["acq_channel", "cohort_month", "life_week"], "as_of": "2026-03-20",
       "formulas": {"f1": "survival(buyers, new_customers)"}})
@case({"measures": ["subscribers", "f1"], "by": ["cohort_week", "life_fortnight"], "as_of": "2026-04-20", "formulas": {"f1": "survival(subscribers)"}})
@case({"measures": ["buyers", "new_customers@total(life_bracket)", "f1"], "by": ["cohort_month", "life_bracket"], "as_of": "2026-03-20",
       "formulas": {"f1": "projected(buyers)"}})
@case({"measures": ["revenue", "f1"], "by": ["life_week", "cohort_month", "country"], "as_of": "2026-04-02",
       "formulas": {"f1": "projected(revenue) / nullif(projected(new_customers), 0)"}})
# in total and subtotal rows the sum of the cells under them, the band Mack's error of a total, across steps too; a tail of steps past the largest found; a measure that mixes projected with another one refused with totals
@case({"measures": ["f1"], "by": ["cohort_month", "life_week"], "as_of": "2026-04-02", "totals": True, "formulas": {"f1": "projected(orders)"}})
@case({"measures": ["buyers", "f1", "f2"], "by": ["life_week", "acq_channel", "cohort_month"], "as_of": "2026-04-02", "subtotals": ["life_week", "acq_channel"],
       "totals": True, "formulas": {"f1": "projected_low(revenue, 0.9)", "f2": "projected(revenue) / nullif(projected(new_customers), 0)"}})
@case({"measures": ["f1", "f2"], "by": ["cohort_week", "life_week"], "as_of": "2026-03-20", "subtotals": ["cohort_week"],
       "formulas": {"f1": "projected(orders, tail, 3)", "f2": "projected_high(subscribers, tail, 3)"}})
@case({"measures": ["f1", "f2"], "by": ["cohort_week", "acq_channel", "life_week"], "as_of": "2026-04-02", "subtotals": ["cohort_week", "acq_channel"], "totals": True,
       "formulas": {"f1": "projected_low(revenue, tail, 2)", "f2": "projected_high(orders, 0.8)"}})
@case({"measures": ["f1"], "by": ["cohort_month", "life_week"], "as_of": "2026-04-02", "totals": True, "formulas": {"f1": "projected(orders) - buyers"}})  # refused
# the bands: Greenwood's of the curve (empty from a share above 1 on), Mack's of the projection (each channel its own)
@case({"measures": ["subscribers", "f1", "f2"], "by": ["cohort_week", "life_week"], "as_of": "2026-04-20",
       "formulas": {"f1": "survival_low(subscribers, new_customers)", "f2": "survival_high(buyers, 0.9)"}})
@case({"measures": ["revenue", "f1", "f2"], "by": ["acq_channel", "cohort_week", "life_week"], "as_of": "2026-04-02",
       "formulas": {"f1": "projected_low(revenue)", "f2": "projected_high(buyers, 0.8)"}})
# `having` true or false on a formula that is a number, not a flag: refused by both (the generator kept a `having` drawn
# for the flag f1 it replaced; the reference answered [])
@case({"measures": ["spent_each@low_wallet@shift(-2, day)", "min_trimmed", "f1"], "by": ["cohort_week", "life_bracket"], "as_of": "2026-02-16",
       "period": ["2026-03-17", "2026-05-25"], "formulas": {"f1": "projected(buyers)"}, "having": {"f1@period_busy": {"not": [True]}}, "limit": 2})
@case({"measures": ["subscribers", "subscribers_at_start", "subscription_days@no_top_mrr"], "by": ["cohort_month", "life_week"], "as_of": "2026-04-30"})
@case({"measures": ["subscribed", "mrr", "avg_subscriptions"], "by": ["life_bracket"], "as_of": "2026-05-15", "cohort": ["2026-01-01", "2026-01-31"]})
@case({"measures": ["buyers", "revenue", "new_customers@total(life_month)"], "by": ["cohort_month", "life_month"], "as_of": "2026-04-30"})
@case({"measures": ["buyers@no_whales", "spend", "orders@D30"], "by": ["life_week"], "as_of": "2026-05-01",
          "period": ["2026-01-01", "2026-02-15"]})
@case({"measures": ["new_customers", "revenue@shift(-1, month)"], "by": ["month", "life_day"], "as_of": "2026-03-01"})
@case({"measures": ["buyers", "retention", "revenue@no_whales", "orders@DAY2+"], "by": ["cohort_month", "life_bracket"], "as_of": "2026-04-30"})
@case({"measures": ["buyers@paid", "arpu", "new_customers@total(life_classic)"], "by": ["life_classic", "cohort_week"], "as_of": "2026-03-15",
          "period": ["2026-01-01", "2026-02-28"]})
@case({"measures": ["revenue", "orders@D30"], "by": ["life_quarter", "life_fortnight"], "as_of": "2026-06-30"})
# a nested formula with no rows: its empty key is typed (PostgreSQL does not stack a text NULL with a number); a trim
# inside an inner statement: ClickHouse finds each CTE only under a name of its own
@case({"measures": ["aov_mix@toys", "retention"], "by": ["life_day"], "as_of": "2026-02-10", "cohort": "last 7 days", "anchor": "signup", "filters": {"acq_agency": ["Northwind"]},
          "totals": True, "fill": False, "formulas": {"f1": "running(orders)"}, "subtotals": False})
@case({"measures": ["aov_mix@toys", "new_customers@total(life_day)"], "by": ["life_day", "cohort_month"], "as_of": "2026-02-10", "cohort": "last 7 days", "anchor": "signup", "filters": {"acq_agency": ["Northwind"]},
          "totals": True, "fill": False, "formulas": {"f1": "running(orders)"}, "subtotals": ["life_day"]})
# @by on a nested measure over a formula per entity: its inner answer is still broken down by the entity (it was not:
# the median of each customer's aov was the aov of all of them)
@case({"measures": ["aov_mix@by(country)", "new_customers@total(life_day)"], "by": ["life_day"], "as_of": "2026-02-10", "cohort": "last 7 days", "anchor": "signup",
          "filters": {"acq_agency": ["Northwind"]}, "totals": True, "fill": False})
@case({"measures": ["min_trimmed@aov_band"], "by": ["life_day"], "as_of": "2026-02-10", "cohort": "last 7 days", "anchor": "signup", "filters": {"acq_agency": ["Northwind"]}, "formulas": {"f1": "aov / nullif(aov, 0)"}})
# {day} in a state's value (subscription_age) is the day read, not a dimension the instance needs a link to
@case({"measures": ["subscription_age", "new_customers@total(life_day)"], "by": ["life_day"], "as_of": "2026-02-10", "anchor": "signup",
          "totals": True, "fill": False, "subtotals": False})
# the cohort size of another anchor repeats in every step of life (it was empty: its inner statement was broken down by the step)
@case({"measures": ["revenue@anchor(first_order)@D7", "retention@DAY6@anchor(first_order)"], "by": ["cohort_week", "life_week"], "as_of": "2026-04-20",
       "anchor": "signup"})
# a bracket of life the entity has not reached by as_of has no day: no negative days held, no state read twice on as_of
@case({"measures": ["open_tickets", "open_tickets_before", "ticket_days", "mrr"], "by": ["life_bracket"], "as_of": "2026-02-28"})
# a forecast in a formula the request does not read: nothing to forecast, nothing refused (the reference refused it)
@case({"measures": ["any_buy.bought", "new_customers@total(life_day)"], "by": ["life_day"], "as_of": "2026-02-10", "cohort": "last 7 days",
       "anchor": "signup", "totals": True, "fill": False, "formulas": {"f1": "forecast(orders, 2, linear)"}, "subtotals": False})
# an average of `THEN 1.0 ELSE 0`, a DECIMAL(2, 1): Trino kept its scale (0.4 where the others say 0.42177)
@case({"measures": ["paid_share_of_orders", "new_customers@total(life_day)"], "by": ["life_day"], "as_of": "2026-02-10", "cohort": "last 7 days", "anchor": "signup",
       "filters": {"acq_agencies__agency": ["Northwind"]}, "totals": True, "fill": False})
# under anchor(signup) the table dated by the first order is an ordinary fact, broken down by the step of life (the
# reference took it for the anchor fact of the request's anchor: the cohort size of all customers, and no row of its own)
@case({"measures": ["cac@anchor(signup)", "any_buy.bought", "new_customers@total(life_day)"], "by": ["life_day"], "as_of": "2026-02-10",
       "totals": True, "fill": False})
@case({"measures": ["arpu@anchor(signup)", "any_buy.bought", "new_customers@total(life_day)"], "by": ["life_day"], "as_of": "2026-02-10",
       "totals": True, "fill": False})
# a cohort's retail month by a step of life: Oracle and Trino read the repeated period arithmetic from inline views
# (_factored; Trino's code for the filter passed its compiler's limit, QUERY_EXCEEDED_COMPILER_LIMIT)
@case({"measures": ["subscribers", "mrr", "orders@no_whales"], "by": ["cohort_retail_month", "life_week", "country"], "as_of": "2026-04-30", "totals": True})
# a triangle by two grains of the cohort date: the cells of the pairs a cohort day makes (a week in two quarters twice)
@case({"measures": ["orders", "subscribers"], "by": ["cohort_week", "life_month", "cohort_quarter", "country"], "cohort": ["2026-01-20", "2026-04-10"],
       "as_of": "2026-05-09", "totals": True})
# steps of life by the calendar: of events and levels, a month ahead and back, another anchor's quarters, every cohort together, a tail
@case({"measures": ["revenue", "subscribers", "subscribers_at_start", "subscription_days"], "by": ["cohort_week", "life_calendar_month"], "as_of": "2026-04-20"})
@case({"measures": ["revenue@shift(1, month)", "buyers@shift(-1, month)", "orders"], "by": ["life_calendar_month"], "as_of": "2026-03-31", "period": ["2026-01-01", "2026-01-31"]})
@case({"measures": ["revenue@total(cohort_month)", "retention", "orders@D30"], "by": ["cohort_month", "life_calendar_month"], "as_of": "2026-04-30", "totals": True})
@case({"measures": ["buyers", "mrr", "new_customers"], "by": ["life_calendar_quarter", "cohort_quarter"], "as_of": "2026-06-30", "anchor": "signup"})
@case({"measures": ["f1", "f2"], "by": ["cohort_month", "life_calendar_month"], "as_of": "2026-03-31", "totals": True,
       "formulas": {"f1": "projected(revenue, tail, 2)", "f2": "survival(buyers, new_customers)"}})
def test_life_steps_agree_with_reference(dirty, dirty_backend, data, req):
    compare(dirty, dirty_backend, data, req)


# pg_duckdb and `limit` (Q, 12 Dec 2026): DuckDB copied a CTE read twice into its readers under the LIMIT, and pg_duckdb
# could not copy its scan of a PostgreSQL table ("pgduckdb_postgres_scan does not exist"; dialect_postgres._limit_outside)
# ... of a nested measure per a dimension only where a row of the window has a value of it (the reference had the others too, 23 Dec 2026)
@case({"measures": ["spread_country@last(7, day)"], "by": ["country"], "as_of": "2026-05-03", "period": ["2026-03-02", "2026-03-02"], "totals": True})
@case({"measures": ["sum_country@last(1, day)@no_top1"], "by": ["day", "status", "channel"], "as_of": "2026-05-03"})
# a window makes rows (23 Dec 2026): of a key without rows in the period, of a day after the last row, by a part of the date, inside a nested measure
@case({"measures": ["revenue@last(1, month)", "orders"], "by": ["status", "channel"], "as_of": "2026-04-20", "period": ["2026-04-18", "2026-04-18"], "totals": True})
@case({"measures": ["buyers@last(2, week)", "refunds"], "by": ["week", "day_of_month", "country"], "as_of": "2026-05-31"})
@case({"measures": ["orders@last(1, quarter)", "median_aov@last(7, day)"], "by": ["fiscal_quarter", "status"], "as_of": "2026-06-20", "fill": False})
@case({"measures": ["arpu_each", "idle_subscribers@vip"], "by": ["acq_campaigns__channel"], "as_of": "2026-01-11", "period": ["2026-02-10", "2026-05-15"]})      # after as_of
@case({"measures": ["idle_subscribers", "week_share_each@ignore(period)"], "by": ["month"], "as_of": "2026-04-20", "period": ["2026-02-10", "2026-05-15"]})
@case({"measures": ["aov@last(7, day)"], "by": [], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup",
       "filters": {"acq_agencies__agency": ["Northwind"], "and": [{"acq_agencies__agency": ["Northwind"]}]}, "sample": 0.5,
       "formulas": {"f1": "any_buy.bought / nullif(any_buy.bought, 0)"}, "having": {"retention": {"between": [0.2505, 0.2505]}}, "limit": 1, "guards": False})
# windows of a fiscal quarter by day with subtotals: Oracle merged the calendar keys of the answer's rows into the
# window's join and computed those rows again for each row of the fact, past 200 s; NO_MERGE (dialect_oracle_plans._keys_apart), 1.5 s
@case({"measures": ["orders_each@last(1, fiscal_quarter)", "campaigns_per_customer@last(1, fiscal_quarter)"], "by": ["orders_not_vip", "day", "account_hour"],
       "as_of": "2026-04-23", "period": "last 2 months", "totals": True, "subtotals": True})
# SQL Server, error 8622: the dimension acq_campaigns__channel and the filter of @acq_paid are one column of the fact's CTE
# under two names, so the filter holds both sides of the join to one value; no hash hint there (dialect_mssql_hash._twins;
# found by a drawn request)
@case({"measures": ["tz_evening@de@acq_paid@last(1, fiscal_quarter)"], "by": ["acq_campaigns__channel", "retail_month"], "as_of": "2026-01-22",
       "anchor": "signup", "subtotals": ["acq_campaigns__channel"]})
# a window whose own cut starts after as_of: empty, not 0, as a plain measure cut so (a drawn case of the integration run,
# 17 Dec 2026: the year to date @after(1 March) as of 16 January showed 0)
@case({"measures": ["guarded_orders@last(1, quarter)@capped@gift_or_paid", "buyers@big_spender@to_date(fiscal_year)@after(2026-03-01)"], "by": [],
       "as_of": "2026-01-16", "anchor": "signup", "filters": {"month_of_year": {"not": [2]}}})
@sharded(window_requests)
# no rows at all (steps of life with measures of the entity table and a fact without one): a window has nothing to read
@case({"measures": ["cac@last(7, day)"], "by": ["month", "life_week"], "as_of": "2026-01-11", "totals": True})
# a window over cohort days (a life window), empty after the last cohort day old enough; outliers ranked in each window
@case({"measures": ["retention@D7@last(7, day)", "buyers@DAY2+@to_date(month)", "spend@D3@last(2, week)", "new_customers@D30@last(1, month)"],
          "by": ["day", "acq_channel"], "as_of": "2026-03-20", "period": ["2026-02-20", "2026-03-31"]})
@case({"measures": ["revenue@no_whales@last(1, month)", "orders@orders_capped@last(2, week)", "arpu@D7@no_top1@last(7, day)",
                       "median_customer@no_whales@last(1, month)", "aov@capped@to_date(year)"],
          "by": ["month", "country"], "as_of": "2026-04-20", "filters": {"country": {"not": ["US"]}}, "totals": True})
# no rows below (no link to plan), subtotals with rows: the empty keys of the rows below have no type (orders_d7 as text)
@case({"measures": ["aov@last(7, day)"], "by": ["acq_up", "orders_d7", "plan"], "as_of": "2026-01-11", "cohort": "last 7 days",
          "filters": {"acq_channel": ["paid"]}, "totals": True, "fill": False, "subtotals": True})
# a trim in a window, broken down by a dimension from a measure: PostgreSQL computed the trim's quantile again for every
# row of the fact (over 30 s on these rows, 0.7 s once the entities to leave out were materialized)
@case({"measures": ["visit_size@D7@no_whales@last(1, quarter)"], "by": ["week", "visit_refunds"], "as_of": "2026-03-25",
          "cohort": ["2026-01-01", "2026-04-26"]})
# a trim in a window by a step of life ranks without the step, as without a window (the reference ranked within it)
@case({"measures": ["new_customers@no_whales@to_date(month)", "orders"], "by": ["life_week", "week"], "as_of": "2026-04-23",
          "cohort": ["2026-01-01", "2026-03-09"], "fill": False})
# windows reading the answer's rows: ClickHouse inlined every part again in each window and refused (error 572)
@case({"measures": ["usd_p90@core@last(1, month)", "visit_size@D30@last(2, week)", "avg_order@ignore(channel, amount)@ignore(segment)@to_date(month)"],
          "by": ["week", "wallet_then", "visit_orders"], "as_of": "2026-05-04", "period": "last 7 days",
          "filters": {"spent": {"between": [0, 0]}, "acq_agency": ["Northwind", "Idle"]}, "formulas": {"f1": "running(orders@big_spender)"}, "subtotals": ["week"]})
# three windows, a trim, `or` over dimensions from measures, the periods of `period` filled, totals: ClickHouse refused
# (error 572, 11 300 plan optimizations against its limit of 10 000) while fill read the answer's rows three times
@case({"measures": ["min_trimmed@last(7, day)", "spent_each@by(country)@by(country)@last(2, week)", "big_orders@median_low@last(1, month)"],
          "by": ["month", "days_held"], "as_of": "2026-05-24", "period": ["2026-01-20", "2026-02-02"], "cohort": ["2026-03-10", "2026-04-27"],
          "anchor": "signup", "filters": {"acq_agencies__agency": ["Northwind"], "or": [{"or": [{"spent": [0.0]}, {"acq_agencies__agency": ["Northwind"], "wallet_then": ["high"]}]},
                           {"or": [{"agency": ["Bluefin"], "acq_agency": ["Northwind"]}, {"acq_agencies__agency": ["Northwind"], "aov_each": [0]},
                                   {"spent": [0.0]}]}]},
          "totals": True, "formulas": {"f1": "running(orders)"}})
# two measures alike in their first 63 bytes: PostgreSQL cut both names to the same column ("ambiguous")
@case({"measures": ["rated_orders@total(channel, cohort_month)@total(channel, cohort_month)@last(7, day)",
                       "rated_orders@total(channel, cohort_month)@total(channel, cohort_month)@to_date(month)"], "by": ["acq_agency"], "as_of": "2026-01-11",
          "cohort": "last 7 days", "anchor": "signup", "totals": True, "fill": False})
# the rows come from a state by a dimension through a bridge (no @by and no window): refused by both
@case({"measures": ["customer_days@by(status)@to_date(month)"], "by": ["segment"], "as_of": "2026-04-01"})
# pg_duckdb 1.2.2: "Invalid Filter" when a dimension from a measure (orders_acq) was a MATERIALIZED CTE read in two places
@case({"measures": ["arpu@last(7, day)"], "by": ["stage_month", "orders_acq"], "as_of": "2026-01-11", "period": ["2026-01-01", "2026-04-24"],
          "anchor": "signup", "filters": {"acq_agency": ["Northwind"]}, "totals": True, "fill": False, "formulas": {"f1": "aov / nullif(aov, 0)"},
          "subtotals": True})
# Trino computed the trim's scores again at each read, in another order: an entity at the cut kept in one, left out in the other
@case({"measures": ["aov@no_whales@last(7, day)"], "by": ["orders_not_vip"], "as_of": "2026-01-11", "cohort": "last 7 days", "totals": True,
       "fill": False})
# a window of a fact without an entity, read whole under a sample: its interval is its value, in the month rows too
# (the window's value is shown up to `as_of` only, and that CASE hid the instance: the interval came out empty)
@case({"measures": ["p25_spend@last(7, day)"], "by": ["acq_up", "month"], "as_of": "2026-01-11", "anchor": "signup",
       "filters": {"and": [{"acq_agencies__agency": ["Northwind"]}]}, "sample": 0.5, "totals": True, "fill": False, "subtotals": True})
# a window by a cohort week after as_of has its value as in any row, 0, not empty (the engine made it empty there), and
# the rows come from the measure without its window (the reference had lost them: a local name hid plain())
@case({"measures": ["ended_subscriptions@last(7, day)"], "by": ["cohort_week", "acq_up"], "as_of": "2026-01-11", "period": ["2026-01-01", "2026-01-27"],
       "sample": 0.5, "totals": True, "fill": False, "subtotals": True})
# SQL Server ran a sample's semi-join to the sampled keys as a nested loop, hashing every customer again for each row
# of the fact (56 s, past the statement timeout); a hash join to the keys, 0.1 s
@case({"measures": ["de_days@last(1, fiscal_quarter)", "subscription_days@by(country)@last(1, month)"], "by": ["country", "acq_up"], "as_of": "2026-03-11",
       "sample": 0.5, "totals": True, "fill": False, "formulas": {"f1": "rank(new_customers@paid)"}, "subtotals": True})
# a forecast read by `having` only, with subtotals: the subtotal rows compute none, and the statement read their
# is_forecast all the same (a column that does not exist, on every database)
@case({"measures": ["revenue_usd@toys@by(month, channel)@last(2, retail_week)"], "by": ["day", "campaigns__acq_channel", "acq_channel"],
       "as_of": "2026-04-02", "period": ["2026-01-02", "2026-02-24"], "formulas": {"f1": "forecast(buyers@completed, 2, smooth, 0.4) - orders"},
       "having": {"session_purchase.bought": {"not": [0]}, "f1@repeat_d7": {"between": [None, 100.0005]}}, "subtotals": ["day"]})
# days of subscriptions to date of a fiscal year next to a window's median: Oracle crossed the 100 000 numbers of __n with
# every subscription before the cut (over 90 s; dialect_oracle_plans._days_lateral)
@case({"measures": ["median_category@by(country)@last(1, month)", "subscription_days@to_date(fiscal_year)"], "by": ["q1_paid", "around_orders", "quarter"],
       "as_of": "2026-02-17", "period": ["2026-01-05", "2026-03-15"], "subtotals": True})
# a nested measure with a window and @ignore(period): its groups are the days of the window, not those of `period`
# (the engine took the period's days up to as_of, the reference evaluator all of them)
@case({"measures": ["daily_revenue@paid@ignore(period)@to_date(retail_quarter)"], "by": [], "as_of": "2026-04-02", "period": ["2026-03-26", "2026-05-09"],
       "cohort": ["2026-02-09", "2026-04-23"], "anchor": "first_order", "formulas": {"f1": "round(mrr_per_sub@total(stage_month) / 9.7, 5)"},
       "having": {"arpu_weeks": {"empty": True}}})
@case({"measures": ["daily_revenue@ignore(period)@to_date(retail_quarter)", "daily_revenue@to_date(retail_quarter)", "orders"], "by": ["month"],
       "as_of": "2026-04-02", "period": ["2026-02-10", "2026-05-09"]})
# pg_duckdb and `limit` under a nested measure with a window (found 12 Dec 2026, fixed by
# dialect_postgres._limit_outside)
@case({"measures": ["late_orders@to_date(month)", "aov_mix@by(cohort_month, acq_channel)@DAY6@to_date(retail_month)", "spend_spread@to_date"], "by": [],
       "as_of": "2026-04-15", "period": "this month", "limit": 1})
# a trim by a state in a window ranks on the window's last day (the closing balance), also shifted; the reference cut the
# days read at the start of `period` when the shift was forward (d13, 12 Dec 2026: 919420.95 against 919825.52, both
# adding the MRR up over the days of the window then)
@case({"measures": ["revenue@no_top_mrr@shift(1, week)@to_date(year)"], "by": [], "as_of": "2026-05-02", "period": ["2026-03-01", "2026-05-02"],
       "guards": False})
# ... a window to date over a shift by months starts where the period of the day read starts: the engine cut the rows
# read at the start of the row's own period moved (869246.03 for 927586.1, and 917 orders for 1230)
@case({"measures": ["revenue@shift(1, quarter)@to_date(year)", "revenue@no_top_mrr@shift(1, month)@to_date(year)", "orders@D7@shift(-1, month)@to_date(quarter)"],
       "by": [], "as_of": "2026-04-20", "period": ["2026-04-01", "2026-04-20"]})
# ... and shifted forward, a day before the state's first day of data reads a later one, which is known: ranked there too
@case({"measures": ["new_subscriptions@no_top_mrr@shift(1, week)@last(7, day)", "new_subscriptions@shift(1, week)@last(7, day)"], "by": ["day"],
       "as_of": "2025-12-16", "period": ["2025-12-05", "2025-12-16"]})
# a dimension over a column that holds instants, in a request's zone: the hour of UTC, as the days are (the reference read
# `hour(event_time)` in the model's zone, New York, whenever the request named another: 5 events against the engine's 4,
# found on main 14 Dec 2026 on every database; any measure by `tz_hour` with a `timezone` differed)
@case({"measures": ["tz_evening@big_spender@known_no_whales@to_date(fiscal_year)", "tz_events@capped@ignore(segment)@to_date(week)"], "by": ["tz_hour"],
       "as_of": "2026-02-10", "period": ["2026-01-17", "2026-05-17"], "timezone": "UTC", "totals": True})
# a window that ignores `period` by month, in May, a row past `period` that a nested measure per a step of life
# makes: 0.0 against 134525.97 on ClickHouse and Trino (the windows' keys written out from `period`, 14 Dec 2026)
@case({"measures": ["arpu_weeks@total(life_week)", "revenue@last(1, month)@ignore(period)"], "by": ["month"], "as_of": "2026-05-09",
       "period": ["2026-01-05", "2026-04-08"], "fill": False})
# a window of a measure of another anchor, on a day of the answer where the measure has no row of its own: 0.0 against
# 66189.13 (its windows ended on the rows of its own inner statement only, 21 Dec 2026)
@case({"measures": ["orders", "revenue@lapsed@anchor(signup)@last(28, day)"], "by": ["day"], "as_of": "2026-05-04",
       "filters": {"and": [{"acq_agencies__agency": ["Northwind"]}]}, "guards": False})
@case({"measures": ["price_tags@anchor(signup)", "arpu@lapsed@anchor(first_order)@to_date(retail_month)", "f1@completed"], "by": ["segment", "week"],
       "as_of": "2026-05-04", "cohort": ["2026-01-02", "2026-05-15"], "anchor": "signup", "filters": {"and": [{"acq_agencies__agency": ["Northwind"]}]},
       "formulas": {"f1": "first(buyers, segment)"}, "guards": False})
# a measure that lifts the period beside a window in a nested formula makes groups of its own (22 Dec 2026: the idle
# subscribers were 0 as soon as the request had a `period`); one that lifts a filter too, or drops a key, makes none
@case({"measures": ["recent_part_each", "idle_subscribers", "idle_subscribers@ignore(period)"], "by": [], "as_of": "2026-04-20",
       "period": ["2026-02-01", "2026-04-20"]})
@case({"measures": ["recent_part_each", "idle_subscribers@ignore(period)", "orders"], "by": ["month"], "as_of": "2026-04-20",
       "period": ["2026-02-10", "2026-05-15"], "totals": True})
@case({"measures": ["recent_part_each@ignore(country)", "idle_subscribers@ignore(period, country)", "idle_subscribers@total(country)", "orders"],
       "by": ["country", "week"], "as_of": "2026-04-20", "period": ["2026-03-10", "2026-04-15"], "filters": {"country": ["DE", "FR"]}})
@case({"measures": ["basic_mrr@gift_or_paid", "moving_revenue@by(country)", "basic_mrr@no_frequent@by(country)"], "by": ["life_classic", "cohort_month"],
       "as_of": "2026-03-15", "limit": 4})
@case({"measures": ["arpu_each@by(month, channel)", "daily_revenue@by(month, channel)", "daily_revenue@last(1, fiscal_quarter)@by(month, channel)"], "by": ["life_week"],
       "as_of": "2026-02-28", "period": ["2026-01-30", "2026-02-10"]})
def test_windows_agree_with_reference(dirty, dirty_backend, data, req):
    compare(dirty, dirty_backend, data, req)


NESTED = ["median_aov", "avg_aov", "daily_revenue", "arpu_each", "median_aov_status", "arppu_country", "aov_week", "tips_day", "spent_day", "aov_mix",
          "guarded_country", "guarded_customer"]
# ... over a formula that reads a state or a funnel's step, and over a funnel's step
NESTED_LIFE = ["best_week", "arpu_weeks", "bracket_aov", "fortnight_country", "held_week"]     # ... per a step of life
NESTED_COHORT = ["cohort_arpu", "cohort_orders", "best_cohort", "cohort_held", "cohort_best_week"]     # ... per a cohort key
NESTED_WINDOWS = ["recent_part_each", "idle_subscribers", "median_recent", "week_share_each", "moving_revenue", "best_country_day", "best_recent", "channel_day",
                  "rolling_aov", "rolling_recent", "rolling_days", "rolling_kept"]    # ... with a window over dates inside
NESTED_STATES = ["mrr_each", "mrr_day", "sub_days_country", "earned_week", "best_cart_rate", "cart_rate_each", "bought_week", "most_carted", "bought_each", "slowest_cart"]


@st.composite
def nested_requests(draw):
    """Requests where every measure is nested over a formula or per a calendar grain, or broken down or filtered by a
    dimension from a formula, a trimmed, shifted or nested measure, so that these are not crowded out."""
    req = draw(requests())
    refs = []
    for _ in range(draw(st.integers(1, 3))):
        mods = draw(st.lists(st.sampled_from(FILTERS + LIVES + TRIMS + SHIFTS + SCOPES + ANCHORS), max_size=2))
        if draw(st.integers(0, 3)) == 0:      # a window over dates on the nested measure: the groups of each row's window
            mods.insert(draw(st.integers(0, len(mods))), draw(st.sampled_from(WINDOWS)))
        refs.append("@".join([draw(st.sampled_from(NESTED + NESTED_STATES + NESTED_LIFE + NESTED_COHORT + NESTED_WINDOWS)), *mods]))
    if draw(st.integers(0, 5)) == 0:          # a group made beside a window by a measure that lifts the period: under a period
        refs.append("@".join([draw(st.sampled_from(["recent_part_each", "idle_subscribers"])), *draw(st.lists(st.sampled_from([*FILTERS, "ignore(period)"]), max_size=1))]))
        req.setdefault("period", span(draw))
        event("a measure that lifts the period beside a window in a nested formula")
    req["measures"] = list(dict.fromkeys(refs))
    req.pop("formulas", None)
    req.pop("having", None)
    if any(r.split("@")[0] in NESTED_LIFE + NESTED_COHORT for r in refs) and draw(st.integers(0, 3)):     # cohorts old enough to have lived some steps
        last = max(START, dt.date.fromisoformat(req["as_of"]) - dt.timedelta(days=draw(st.integers(0, 60))))
        req["cohort"] = [str(START), str(last)]
    if draw(st.booleans()):
        req["by"] = list(dict.fromkeys([draw(st.sampled_from(["aov_each", "customer_aov", "visit_aov", "aov_de", "kept_orders", "period_aov", "around_orders",
                                                                "period_country_buyers", "signup_d7"])), *req["by"][:1]]))
    if not req["by"]:
        req.pop("totals", None)
        req.pop("fill", None)
    return sort_kept(req)


# a median over a nested measure by cohort, life bracket and hour of the account, with totals and subtotals: SQL Server
# computed the brackets' scalar subquery and the parts again for every key, past 120 s; one list of VALUES
# (values_upto) and the answer's keys hashed where no value is filtered above (_values_kept), 1.9 s (Q, 12 Dec 2026)
# shrunk among the rows of a month, of the values of a key, in subtotals: the reference reads it since 23 Dec 2026
@case({"measures": ["orders", "f1", "f2"], "by": ["month", "country"], "as_of": "2026-04-20", "totals": True, "subtotals": True,
       "formulas": {"f1": "shrunk(orders@refunded, orders)", "f2": "shrunk(orders@refunded, orders, country)"}})
# `round`: the value shown, its sort, `limit` and `having`, totals counted and then rounded, a share that is not, a rank over the values shown (23 Dec 2026)
@case({"measures": ["cash", "cash_spare", "cash_each", "cash@share(paid)", "cash@delta(-1, month)", "f1"], "by": ["month", "country"], "as_of": "2026-04-20", "totals": True,
       "subtotals": True, "formulas": {"f1": "rank(cash)"}, "having": {"cash": {"gt": 100}}, "sort": ["cash", "desc"]})
@case({"measures": ["cash", "cash_spare", "orders"], "by": ["channel"], "as_of": "2026-04-20", "sample": 0.5, "sort": ["cash", "desc"], "limit": 2, "totals": "shown"})
@case({"measures": ["cash", "cash_each"], "by": ["country"], "as_of": "2026-04-20", "sort": ["cash", "desc"], "limit": 2, "others": True})
# a guard on the base measure of a nested one: asked in each group (it was lost per a dimension and per entity until 23 Dec 2026)
@case({"measures": ["guarded_country", "guarded_customer", "guarded_customer@no_whales", "guarded_customer@last(1, month)"], "by": ["month"], "as_of": "2026-04-20", "totals": True})
@case({"measures": ["guarded_country@D30", "guarded_customer@share(paid)", "guarded_customer@delta(-1, month)"], "by": ["country"], "as_of": "2026-04-20",
       "period": ["2026-02-01", "2026-03-31"], "subtotals": True})
@case({"measures": ["guarded_customer@anchor(signup)", "guarded_country@total"], "by": ["channel"], "as_of": "2026-04-20", "guards": False})
@case({"measures": ["median_aov_status@big_visits_out", "arppu_country@gift_or_paid"], "by": ["cohort_retail_month", "life_bracket", "account_hour"],
       "as_of": "2026-04-08", "totals": True, "subtotals": True})
# ranked by a base measure with a guard: in a trim, a cap, a window, a comparison, in the groups of a nested measure, a dimension's bins and quantiles, without the guards
@case({"measures": ["revenue@no_top_loyal", "loyal_revenue@loyal_capped", "revenue@no_top_loyal@last(28, day)", "median_aov@no_top_loyal"], "by": ["month", "country"], "as_of": "2026-04-02", "totals": True})
@case({"measures": ["revenue@no_top_loyal@relative_change(-1, month)", "daily_revenue@no_top_loyal", "orders"], "by": ["loyal_third"], "as_of": "2026-04-02", "period": ["2026-02-10", "2026-04-20"]})
@case({"measures": ["revenue@no_top_loyal", "loyal_revenue@loyal_capped", "orders"], "by": ["loyal_band"], "as_of": "2026-04-02", "guards": False, "totals": True})
@sharded(nested_requests)
# per a cohort key (the average cohort, 12 Dec 2026): a cohort a part of which has lived the window is no group (March as
# of 20 April), in its own row either; with `cohort` ending on the last day old enough it is; with a dimension, by a step
# of life, in total rows, under modifiers and a window
@case({"measures": ["cohort_arpu", "arpu@D30", "cohort_best_week"], "by": [], "as_of": "2026-04-20"})
@case({"measures": ["cohort_arpu", "arpu@D30", "cohort_held"], "by": ["cohort_month"], "as_of": "2026-04-20"})
@case({"measures": ["cohort_arpu", "cohort_orders@D7"], "by": ["cohort_month"], "as_of": "2026-04-20", "cohort": ["2026-01-01", "2026-03-22"], "totals": True})
@case({"measures": ["cohort_orders", "best_cohort@total(country)", "cohort_arpu@total(life_week)"], "by": ["country", "life_week"], "as_of": "2026-04-20",
       "totals": True, "fill": False})
@case({"measures": ["best_cohort", "cohort_arpu@no_whales@paid", "cohort_best_week@anchor(signup)"], "by": ["week"], "as_of": "2026-04-20",
       "period": ["2026-02-01", "2026-04-20"], "totals": True})
@case({"measures": ["cohort_orders@last(1, month)", "cohort_arpu@shift(-1, month)"], "by": ["month"], "as_of": "2026-04-20", "period": ["2026-02-01", "2026-04-20"]})
# the rows come from the same nested measure without @total: trimmed by a state, by the lifecycle, refused by both
@case({"measures": ["median_aov@no_top_mrr@total"], "by": ["month", "lifecycle_month", "acq_up"], "as_of": "2026-05-31", "totals": True, "fill": False, "subtotals": True})
# @by and @ignore(period) on a nested measure over a formula: it makes no rows of its own (the paid customers without a channel)
@case({"measures": ["median_aov@paid", "median_aov@by(country)"], "by": ["acq_up"], "as_of": "2026-01-11", "period": "last 7 days",
          "anchor": "signup", "totals": True, "fill": False})
@case({"measures": ["median_aov@ignore(period)", "avg_aov@by(month)", "revenue"], "by": ["month", "country"], "as_of": "2026-04-01",
          "period": ["2026-02-01", "2026-03-31"], "subtotals": True})
# a nested formula whose inner statement has no rows (orders have no link to a category): empty, keys keep their type
@case({"measures": ["median_aov"], "by": [], "as_of": "2026-01-11", "anchor": "signup", "filters": {"category": ["toys"]}})
@case({"measures": ["median_aov", "median_aov@toys"], "by": ["visit_orders"], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup",
          "filters": {"acq_agency": ["Northwind"]}})
# CTEs of the same name in the outer and the inner statements (p0, g): ClickHouse did not find the inner one
@case({"measures": ["median_aov@was_big"], "by": [], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup",
          "filters": {"acq_agency": ["Northwind"]}})
# filters on two states in force and a breakdown by two dimensions from measures: PostgreSQL found the states and computed
# the measures again for every row it misjudged as one (over 30 s); each computed once (MATERIALIZED), 0.1 s
@case({"measures": ["median_aov"], "by": ["visit_aov", "customer_aov"], "as_of": "2026-03-21", "anchor": "signup",
          "filters": {"tier_then": ["entry"], "plan_then": ["pro", "legacy"]}, "totals": True, "fill": False, "subtotals": True})
# a nested measure with a life window whose cohorts are all too young: empty in the totals row too, not the sum over no groups
@case({"measures": ["tips_day@D30"], "by": ["acq_up", "month"], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup",
          "totals": True, "fill": False, "subtotals": True})
# a funnel and states through a bridge: a key in each category of its best start (two at the same minute), a state once
# in each segment of its customer; `every` value passes; a dimension through another role of its table
@case({"measures": ["purchase.viewed", "purchase.bought", "product_purchase.bought@toys"], "by": ["category"], "as_of": "2026-03-01", "totals": True})
@case({"measures": ["subscribers", "mrr@not_vip", "avg_subscriptions", "ended_subscriptions", "earned"], "by": ["segment", "month"],
          "as_of": "2026-03-01", "period": ["2026-01-01", "2026-02-28"], "filters": {"segment": {"not": ["b2b"], "every": True}}, "totals": True})
@case({"measures": ["revenue@not_vip", "buyers", "spend"], "by": ["acq_campaigns__channel", "acq_agencies__agency"], "as_of": "2026-03-01",
          "filters": {"acq_campaigns__channel": ["paid"]}, "totals": True})
@case({"measures": ["orders", "revenue"], "by": ["orders_not_vip"], "as_of": "2026-03-01", "totals": True})   # vip: left out, empty
# a nested measure per customer under a trim per visit: the rows carry the visit next to the customer (ClickHouse read an
# alias of the visit as __entity in place of the customer)
@case({"measures": ["median_aov@big_visits_out"], "by": [], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup",
       "filters": {"acq_agency": ["Northwind"]}})
@case({"measures": ["median_aov@anchor(signup)", "arpu_each@anchor(signup)"], "by": ["around_orders", "cohort_month"], "as_of": "2026-04-20",
       "period": ["2026-02-01", "2026-02-28"]})
# by a step of life and a cohort's retail month: the retail period's arithmetic copied into itself, 200 000 characters;
# Oracle's hard parse ran past 70 s and the PGA limit (ORA-04036), 0.8 s with the repeated expressions computed once
@case({"measures": ["median_aov@total(category)", "avg_aov", "spent_day@cheap_d30@period_busy"], "by": ["channel", "life_month", "cohort_retail_month"],
       "as_of": "2026-02-08", "period": "this week", "cohort": ["2026-04-17", "2026-04-24"], "fill": False})
# by a dimension from a trimmed measure, under a condition on two more: SQL Server computed the trim again for each
# customer (an IN in a CASE) and for each group (a join on IS NOT DISTINCT FROM), past the statement timeout; 3.4 s
@case({"measures": ["tips_day", "aov_week@anchor(signup)", "aov_mix@no_whales@aov_band"], "by": ["kept_orders", "acq_up"], "as_of": "2026-04-17",
       "period": "last 7 days", "cohort": ["2026-02-04", "2026-05-06"], "fill": False})
# a customer new in a week after as_of with no order in it: the revenue is empty there, not 0, for one customer too
@case({"measures": ["arpu_each"], "by": ["month", "week", "acq_up"], "as_of": "2026-01-11", "period": ["2026-01-01", "2026-01-14"], "totals": True,
       "fill": False, "subtotals": True})
# a window over dates on a nested measure over a formula, in its formula, in a nested measure under it (refused until
# 11 Dec 2026): the groups of each row's window; by day a moving average; a shift, a life window, a trim, another anchor
@case({"measures": ["median_aov@last(1, month)", "daily_revenue@last(7, day)", "median_recent", "week_share_each", "orders"], "by": ["week"],
       "as_of": "2026-04-02"})
@case({"measures": ["daily_revenue@last(7, day)", "moving_revenue", "revenue"], "by": ["day"], "as_of": "2026-04-02", "period": ["2026-03-01", "2026-04-10"]})
@case({"measures": ["median_aov@last(1, month)@shift(-1, month)", "arpu_each@D7@to_date(year)", "median_aov@last(7, day)@no_whales",
                    "median_aov@last(1, month)@anchor(signup)", "best_recent"], "by": ["month", "country"], "as_of": "2026-04-02", "totals": True})
# ... alone: the rows of the measures without their windows, not cut to as_of on the current side of a delta
@case({"measures": ["moving_revenue@delta(-1, week)", "week_share_each@relative_change(-1, week)"], "by": ["week"], "as_of": "2026-04-02"})
# ... whose windows end at each day or week it goes over (23 Dec 2026): by a longer period, by none, with fewer keys, trimmed there
@case({"measures": ["moving_revenue", "rolling_aov", "rolling_recent", "rolling_days", "rolling_kept"], "by": ["month"], "as_of": "2026-04-02",
       "period": ["2026-02-10", "2026-04-20"], "totals": True})
@case({"measures": ["moving_revenue@no_whales", "rolling_kept@total(country)", "rolling_aov@paid"], "by": ["country", "quarter"], "as_of": "2026-04-02"})
@case({"measures": ["moving_revenue@shift(-1, month)", "orders"], "by": ["month"], "as_of": "2026-04-02"})       # the days of the month before
@case({"measures": ["mrr_day@shift(-1, month)", "mrr_day@parallel(-1, quarter)", "moving_revenue@relative_change(-1, quarter)"], "by": ["quarter", "country"], "as_of": "2026-04-02",
       "period": ["2026-02-10", "2026-04-20"], "totals": True})
@case({"measures": ["mrr_day@shift(1, month)", "moving_revenue@shift(1, month)"], "by": ["week"], "as_of": "2026-04-02"})
# shifted, the groups are the periods of the rows' own dates (23 Dec 2026): days and weeks by a month, months by weeks, a trim, a comparison, a window, whole months
@case({"measures": ["daily_revenue@shift(-1, month)", "aov_week@delta(-1, month)", "daily_revenue@no_whales@relative_change(-1, month)", "daily_revenue@parallel(-1, month)"],
       "by": ["month"], "as_of": "2026-04-02", "period": ["2026-02-10", "2026-04-20"], "totals": True})
@case({"measures": ["best_country_day@shift(-1, quarter)", "daily_revenue@last(28, day)@shift(-1, month)", "aov_week@shift(-2, day)", "spent_day@shift(1, retail_year)"],
       "by": ["country", "week"], "as_of": "2026-04-02"})
@case({"measures": ["daily_revenue@shift(-1, month)", "tips_day@D7@shift(-1, month)"], "by": ["day"], "as_of": "2026-03-20", "period": ["2026-02-20", "2026-03-20"]})
# ... under another nested measure in an answer without a calendar key: the windows end on as_of at every level
@case({"measures": ["arpu_each@last(7, day)", "best_country_day@last(7, day)"], "by": ["cohort_retail_month", "plan_then"], "as_of": "2026-05-06",
       "period": ["2026-02-19", "2026-04-30"], "totals": True, "limit": 4})
@case({"measures": ["best_country_day@DAY6@DAY6@last(7, day)", "aov@last(1, month)"], "by": ["wallet_then", "week"], "as_of": "2026-02-25", "totals": True,
       "fill": False, "having": {"earned@D30@usd_big@share(core)": {"between": [None, 1000.0005]}}})
@case({"measures": ["tz_evening@to_date(retail_quarter)", "campaigns_per_customer@agency_capped@total@last(2, retail_week)",
                    "best_country_day@de@last(1, fiscal_quarter)"], "by": ["segment", "channel"], "as_of": "2026-01-29"})
# ... the measure under it broken down by fewer keys: the calendar keys of the rows are at other positions there
@case({"measures": ["channel_day@last(7, day)", "moving_revenue@total(country)", "orders"], "by": ["country", "week"], "as_of": "2026-04-02"})
@case({"measures": ["channel_day@last(7, day)"], "by": ["country", "week"], "as_of": "2026-04-02", "totals": True})
# a window under a nested measure whose `period` starts after the last day read has no group: empty, not 0 (found on Trino and Oracle)
@case({"measures": ["tips_day@was_big@to_date(year)", "aov_mix@no_frequent@to_date(year)"], "by": ["spent_bins"], "as_of": "2026-05-09",
       "period": ["2026-04-14", "2026-04-22"], "totals": True})
# Oracle: an inner statement that reads the answer's rows named its CTEs as the answer does (ORA-32034), read them from the
# rows a trim ranks, and read rows that an inner statement of the stand-in made (ORA-32036)
@case({"measures": ["week_share_each", "orders"], "by": ["week"], "as_of": "2026-04-02"})
@case({"measures": ["arpu_each@no_whales@shift(-1, fiscal_quarter)@last(1, month)"], "by": ["campaigns__acq_channel", "fiscal_quarter"], "as_of": "2026-04-02"})
@case({"measures": ["arpu_each@no_whales@shift(-1, fiscal_quarter)@last(1, month)"], "by": ["fiscal_quarter"], "as_of": "2026-04-02"})
# a sample, and a nested measure per a dimension over another nested measure, of another anchor: its groups' values are
# scaled in the inner answer of that anchor as in the answer's own (the reference evaluator left them the sample's: a quarter)
@case({"measures": ["best_country_day@anchor(first_order)@completed", "arppu_country@DAY2+", "arpu_weeks"], "by": ["aov_de", "period_country_buyers"],
       "as_of": "2026-05-08", "anchor": "signup", "filters": {"signup_d7": [0]}, "sample": 0.25, "cohort": ["2026-01-01", "2026-04-23"]})
def test_nested_and_dimensions_from_measures_agree_with_reference(dirty, dirty_backend, data, req):
    compare(dirty, dirty_backend, data, req)


@st.composite
def sampled_requests(draw):
    """Requests read from a sample of the customers, so that samples are not crowded out by the rest of the strategy."""
    req = draw(st.sampled_from([requests, window_requests, triangle_requests]).flatmap(lambda s: s()))
    return {**req, "sample": draw(st.sampled_from(SAMPLES))}


@case({"measures": ["country_day_revenue", "new_customers@total(life_day)"], "by": ["life_day"], "as_of": "2026-02-10", "anchor": "signup",
       "totals": True, "fill": False, "subtotals": False, "sample": 0.5})  # a nested measure per a grain: its own instance, no fact
@case({"measures": ["any_buy.bought", "f1"], "by": ["acq_up"], "as_of": "2026-01-11", "cohort": "last 7 days", "totals": True, "fill": False,
       "formulas": {"f1": "any_buy.bought / nullif(aov_week, 0)"}, "sample": 0.5})  # a nested measure a sample cannot estimate: no fact to name
@case({"measures": ["aov@shift(-1, period)", "new_customers@total(life_day)"], "by": ["life_day"], "as_of": "2026-02-10", "period": "last 7 days",
       "cohort": "last 7 days", "anchor": "signup", "sample": 0.5})  # the note reads the measures with the request's period
@case({"measures": ["orders", "f1", "f2"], "by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-10", "totals": True, "sample": 0.5,
       "formulas": {"f1": "forecast(orders, 2, linear)", "f2": "forecast_low(orders, 2, linear, 0.9)"}})  # intervals, then is_forecast
@case({"measures": ["buyers", "f1", "f2"], "by": ["cohort_month", "life_week"], "as_of": "2026-03-20", "sample": 0.25,
       "formulas": {"f1": "projected(buyers)", "f2": "survival(buyers, new_customers)"}})  # intervals empty in the rows of is_estimate
# @by drops account_hour and the measure alone makes no rows: they would come from the same measure without @by, the
# ends of interval rows by the hour (refused by both from 9 to 12 Dec 2026: an end was a day; now its moment)
@case({"measures": ["ended_subscriptions@by(country)@last(7, day)"], "by": ["acq_up", "account_hour"], "as_of": "2026-01-11", "sample": 0.5,
       "totals": True, "fill": False})
# a measure with no link to a key of the breakdown (orders have no session): empty, its interval too (the reference failed)
@case({"measures": ["revenue"], "by": ["acq_up", "session_carts"], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup",
       "sample": 0.5, "totals": True, "fill": False, "subtotals": True})
# a guarded measure has its instance's interval where the guard shows it (until 9 Dec 2026: none)
@case({"measures": ["guarded_orders"], "by": ["acq_up"], "as_of": "2026-01-11", "sample": 0.5, "totals": True, "fill": False})
# review of 9 Dec 2026: a guard read the scaled value (11 sampled buyers passed `buyers >= 20` as 22)
@case({"measures": ["arppu", "revenue", "buyers"], "by": ["plan_then", "wallet_then"], "as_of": "2026-01-19", "fill": False, "sample": 0.5})
@case({"measures": ["guarded_orders", "orders", "guarded_arpu", "guarded_median"], "by": ["country"], "as_of": "2026-04-30", "sample": 0.5,
       "period": ["2026-02-01", "2026-02-03"]})
# ... the rows only a measure the sample cannot estimate makes were missing (no rows at all here)
@case({"measures": ["campaigns_used"], "by": ["country"], "as_of": "2026-03-01", "period": ["2026-01-02", "2026-01-04"], "sample": 0.5})
@case({"measures": ["late_orders", "campaigns_used"], "by": ["around_orders"], "as_of": "2026-03-01", "sample": 0.5})
# ... `sample: 1` read the rows without an entity (5010 orders, 5007 at 0.99999999)
@case({"measures": ["orders", "revenue", "buyers", "new_customers", "spend"], "by": [], "as_of": "2026-04-30", "sample": 1})
# ... a nested measure over a formula per a dimension: its groups' values from the scaled measures (until then empty)
@case({"measures": ["aov_week", "arppu_country", "daily_revenue", "median_aov_status", "weakest_country"], "by": ["month"], "as_of": "2026-04-30",
       "period": ["2026-02-01", "2026-03-31"], "sample": 0.5})
# a measure of a fact of intervals read on its starts or ends has an interval
@case({"measures": ["new_subscriptions", "ended_subscriptions@paid", "tickets_closed"], "by": ["plan_then", "country"], "as_of": "2026-04-30",
       "sample": 0.25, "totals": True})
@case({"measures": ["orders", "revenue"], "by": ["country"], "as_of": "2026-04-30", "sample": 0.5, "sort": ["orders", "desc"], "limit": 2})
# a measure the sample cannot estimate still makes its rows: a window by a step of life is refused as without the sample
# (the engine answered, its rows left out)
@case({"measures": ["campaigns_used@last(7, day)"], "by": ["cohort_month", "life_week"], "as_of": "2026-01-11", "cohort": "last 7 days",
       "anchor": "signup", "totals": True, "fill": False, "guards": False, "sample": 0.5})
# pg_duckdb and `limit` (Q, 12 Dec 2026): DuckDB copied a CTE read twice into its readers under the LIMIT, and pg_duckdb
# could not copy its scan of a PostgreSQL table ("pgduckdb_postgres_scan does not exist"; dialect_postgres._limit_outside)
@case({"measures": ["checkout.carted@by(status)@anchor(first_order)", "any_buy.viewed@total(category)@total(acq_channel)", "strict_cart.minutes"],
       "by": ["life_month"], "as_of": "2026-02-17", "period": ["2026-04-04", "2026-04-05"], "cohort": ["2026-02-26", "2026-05-05"], "anchor": "signup",
       "totals": True, "fill": False, "having": {"spent_max@ignore(country)@anchor(first_order)@no_frequent": {"gt": 20.5},
       "spread@no_top_usd@total(lifecycle_week)@eur": {"between": [0.2505, 100.0005]}}, "limit": 1, "sample": 0.25})
# a count of another anchor without rows of its own in a row after as_of that another measure makes: empty (SEMANTICS
# section 5), as the engine said; the reference's inner answer had been made before it knew those rows, and gave 0
# (W, 12 Dec 2026, found by this test once two modifiers were added to the draws)
@case({"measures": ["ended_subscriptions@no_top_usd@anchor(signup)", "arpu_weeks", "tickets_closed@D30@anchor(signup)@share(anchor(signup))", "usd_each"],
       "by": ["month", "orders_acq"], "as_of": "2026-03-28", "cohort": ["2026-03-07", "2026-05-04"], "fill": False, "sample": 0.25})
@case({"measures": ["ended_subscriptions@anchor(signup)", "orders"], "by": ["month", "country"], "as_of": "2026-03-28", "cohort": ["2026-03-07", "2026-05-04"],
       "fill": False})
# ClickHouse, TOO_MANY_QUERY_PLAN_OPTIMIZATIONS (11 640 of 10 000): four windows by day and month read their keys from the
# answer's rows, which read every part, so the statement was planned five times over (14 Dec 2026)
@case({"measures": ["min_trimmed", "avg_order@to_date(month)@DAY0+@share(two_paid)", "repeat_share@no_top_usd@period_busy@share(to_date(retail_month))"],
       "by": ["day", "month"], "as_of": "2026-04-23", "period": "this quarter", "limit": 3, "sample": 0.25})
# a shift back by a step of life moved rows past as_of into the cells: `orders` 580 for 503, so `survival` and every other
# measure there counted the days after as_of (the step was judged lived by the row's own cohort, which a shift does not
# move; TO, 21 Dec 2026)
@case({"measures": ["mrr_per_sub", "campaigns_per_customer@shift(-1, month)@anchor(signup)", "f1"], "by": ["life_fortnight", "cohort_month"],
       "as_of": "2026-03-22", "sample": 0.25, "formulas": {"f1": "survival(revenue, new_customers)"}})
# ... and a shift forward counted the ends after as_of in an open bracket (31+: 35 for 18)
@case({"measures": ["ended_subscriptions@shift(1, month)", "tickets_closed@shift(1, month)", "orders@shift(-1, month)"],
       "by": ["life_bracket", "cohort_month"], "as_of": "2026-03-22"})
# by country, of a measure per country: a window whose rows have none makes no row (the reference made one; the big run of 23 Dec 2026)
@case({"measures": ["spread_country@to_date(fiscal_year)@share(was_big)@capped@shift(1, retail_week)", "best_recent@shift(1, retail_year)", "days_per_sub@parallel(1, week)"],
       "by": ["acq_channel", "country"], "as_of": "2026-05-16", "period": "last retail_quarter",
       "filters": {"and": [{"signup_d7": [1, 0], "channel": {"starts_with": "paid"}}]}, "totals": True, "sort": "days_per_sub@parallel(1, week)", "sample": 1})
# a trim ranked by a state through a bridge is refused with a sample as without it, also of a measure the sample cannot estimate that makes no rows
# (the engine left it empty)
@case({"measures": ["campaigns_used@no_top_mrr@ignore(period)", "orders"], "by": ["segment"], "as_of": "2026-04-02", "period": ["2026-02-01", "2026-04-02"], "sample": 0.5})
# a formula of words takes no sample (the reference answered one; the big run of 23 Dec 2026, round 3)
@case({"measures": ["settled_n", "f1@was_big"], "by": [], "as_of": "2026-01-11", "period": ["2026-02-05", "2026-03-22"], "anchor": "signup",
       "formulas": {"f1": "CASE WHEN round(tip_share@big_visits_out, 9) > round(any_buy.carted, 9) THEN 'up' ELSE 'down' END"}, "sample": 0.7})
@sharded(sampled_requests)
def test_samples_agree_with_reference(dirty, dirty_backend, data, req):
    compare(dirty, dirty_backend, data, req)


# a funnel's time to convert in the row is_other is a median of the merged keys' times, not built in the reference
MERGE_SKIPPED = ["slowest_cart", *(re.escape(f"{f}.{t.name}") for f, fn in DIFF_MODEL.funnels.items() for t in fn.times)]


@st.composite
def min_group_requests(draw):
    """Requests on the model with a min_group (`buyers >= 20`), most broken down by a dimension so that its small groups
    are merged into the row is_other; no subtotals (each level would merge on its own: tested in test_engine)."""
    req = draw(requests())
    req.pop("subtotals", None)
    # forecast, backtest, zscore, anomaly and projected are refused with a merge, survival needs a step of life (never merged); the
    # other calculations are empty in the row is_other (SEMANTICS 5).
    # Not drawn either: a funnel's time to convert (a median of the merged keys' times, not built in
    # the reference) and a measure of another anchor (@anchor(...): which rows it makes with a merge is left open)
    if not draw(st.integers(0, 2)):      # a nested measure over a formula: its groups merged inside, as the answer's rows are
        for _ in range(draw(st.integers(1, 2))):
            mods = draw(st.lists(st.sampled_from(FILTERS + LIVES + TRIMS + SHIFTS + SCOPES), max_size=2))
            ref = "@".join([draw(st.sampled_from(NESTED + NESTED_STATES + NESTED_LIFE + NESTED_COHORT)), *mods])
            req["measures"] = [ref, *(m for m in req["measures"] if m != ref)][:4]
    texts = [*req["measures"], *(req.get("having") or {}), *(req.get("formulas") or {}).values()]
    assume(not any(re.search(r"\b(forecast\w*|backtest\w*|zscore|anomaly|expected\w*|survival\w*|projected\w*)\b|@anchor\(", t, re.IGNORECASE) for t in texts))
    assume(not any(re.search(rf"(?<![\w.])({'|'.join(MERGE_SKIPPED)})(?![\w])", t) for t in texts))
    if draw(st.integers(0, 3)) and not any(d in DIFF_MODEL.dimensions for d in req["by"]):
        extra = draw(st.sampled_from(["country", "channel", "plan_then", "stage_month"]))
        req["by"] = list(dict.fromkeys([*req["by"][:1], extra]))      # `by` stage_month once (the engine refuses a key twice)
    return sort_kept(req)


# a rank over every level: none in the merged row, which was ranked with the totals row aside (rank 1)
@case({"measures": ["orders", "f1"], "by": ["month", "country"], "as_of": "2026-04-30", "totals": True, "formulas": {"f1": "rank(orders, all_levels)"}})
# the small countries of each month merged into that month's row is_other; on a sample the condition reads it as it is
@case({"measures": ["orders", "buyers", "revenue@no_whales"], "by": ["month", "country"], "as_of": "2026-04-30", "totals": True})
@case({"measures": ["orders", "aov"], "by": ["country", "channel"], "as_of": "2026-04-30", "sample": 0.5, "sort": ["orders", "desc"], "limit": 4})
@case({"measures": ["revenue", "share_country"], "by": ["week", "channel"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-04-30",
       "formulas": {"share_country": "revenue / nullif(revenue@total, 0)"}})
# a trim named reads the fact it ranks by, where it has nothing to trim too: merged (the reference did not merge)
@case({"measures": ["any_buy.bought", "avg_subscriptions@share(big_visits_out)"], "by": ["plan_then"], "as_of": "2026-01-25",
       "cohort": ["2026-01-01", "2026-02-22"], "guards": False})
# ... and a cap named inside a request's formula, where it caps nothing: merged (the reference read only the formula's name)
@case({"measures": ["tz_cart.carted", "f1"], "by": ["lifecycle_week", "channel"], "as_of": "2026-04-25", "totals": True,
       "formulas": {"f1": "coalesce(open_at_7@total(stage_month)@agency_capped, 0) + 2.5"},
       "having": {"tz_cart.carted": {"lt": 0.5}, "f1": {"not": [0]}}})
# a nested measure over a state's days, merged inside: Oracle refused its inner statement reading the answer's `small`
# (ORA-32036); there it writes its own
@case({"measures": ["sub_days_country", "revenue@de", "arppu_gap", "tz_viewers@no_frequent"], "by": ["plan_then"], "as_of": "2026-04-02",
       "period": "last month", "anchor": "signup", "limit": 6})
# the share of a trimmed measure with min_group: SQL Server joined the groups' keys by IS NOT DISTINCT FROM in nested
# loops (58 s; a HASH hint on that join too, dialect_mssql_hash._hash_ctes)
@case({"measures": ["mixed@share(paid)"], "by": ["visit_refunds"], "as_of": "2026-01-11", "cohort": ["2026-01-01", "2026-02-19"], "totals": True, "fill": False})
# pg_duckdb and `limit` (Q, 12 Dec 2026): DuckDB copied a CTE read twice into its readers under the LIMIT, and pg_duckdb
# could not copy its scan of a PostgreSQL table ("pgduckdb_postgres_scan does not exist"; dialect_postgres._limit_outside)
@case({"measures": ["mixed", "session_purchase.viewed"], "by": [], "as_of": "2026-04-29", "period": ["2026-03-26", "2026-05-04"], "limit": 1})
@case({"measures": ["aov_mix@shift(1, retail_week)", "bought_each", "spread@by(cohort_month, acq_channel)"], "by": [], "as_of": "2026-03-04",
       "period": ["2026-01-22", "2026-02-03"], "cohort": "this year", "having": {"spread@by(cohort_month, acq_channel)": {"empty": True}}, "limit": 6})
# a plan with a new customer and no order on a day: a small group by the rows the answer's `fill` adds (0 buyers). Oracle's
# inner statement wrote its own `small` without them, and the group stayed a row of its own (36 rows against 35)
@case(OWN_SMALL := {"measures": ["p25_spend@completed", "arpu_each@total(life_week)"], "by": ["plan_then", "day"], "as_of": "2026-05-09",
                    "period": ["2026-01-05", "2026-02-06"], "totals": True})
# a sample and a nested measure over a funnel's step, which the sample cannot estimate (empty): its refusals were asked
# of a fact it does not have (KeyError 'None' on every database); they are its inner statement's
@case({"measures": ["median_aov", "most_carted@ignore(country)@acq_paid", "tz_events"], "by": ["category", "lifecycle_month"], "as_of": "2026-03-01",
       "period": ["2026-02-17", "2026-03-05"], "filters": {"category": {"not": ["gifts"]}}, "sample": 1, "fill": False, "sort": ["category", "asc"]})
# an OR of a dimension through a bridge and a dimension of a state, on a state: the bridge's rows were cut before the days
# were read, by the wallet at the subscription's start (33.5 against 31.33; W, 12 Dec 2026). Now read on the day read
@case({"measures": ["subscription_age", "mrr", "subscribers"], "by": [], "as_of": "2026-03-24", "period": ["2026-01-06", "2026-05-30"],
       "filters": {"or": [{"segment": ["b2b"]}, {"wallet_then": {"not": ["high"]}}]}})
# a nested measure with a window that ignores `period`, in a row past it that another measure makes (May): ClickHouse and
# Trino wrote its windows' keys from `period`, so the row had no window (empty against 115.419; 14 Dec 2026)
@case({"measures": ["bought_week", "arpu_weeks@total(life_week)", "best_recent@ignore(period, country)", "open_at_7@was_big"], "by": ["fiscal_quarter", "stage_month"],
       "as_of": "2026-05-09", "period": ["2026-01-05", "2026-04-08"], "fill": False})
# a breakdown by agency filtered on the acquisition agency (the same table joined twice): `small`'s copy of the orders'
# rows read other columns than the answer's, and DuckDB 2.0.1's common_subplan optimizer took one agency for the other,
# every agency merged into the row of none (22189.45 against 12099.19 for Northwind in January). One CTE of the rows now;
# then a nested measure, whose inner statement had a third copy
@case({"measures": ["carts@DAY1@de@known_no_whales", "f1"], "by": ["agency", "lifecycle_month", "fiscal_quarter"], "as_of": "2026-04-04",
       "filters": {"or": [{"or": [{"visit_orders": {"in": [0, 2]}, "currency": {"not": ["GBP", "EUR"]}}, {"acq_agencies__agency": ["Northwind"]},
                                {"acq_agency": {"empty": True}}]}]},
       "timezone": "Europe/Berlin", "sample": 1, "totals": True, "formulas": {"f1": "coalesce(aov_recent, 0) + 2.5"}})
# a cut in words inside a formula: the reference read before(this month) without its space, and refused it
@case({"measures": ["f1", "orders"], "by": ["agency"], "as_of": "2026-04-26", "formulas": {"f1": "revenue@before( this  month ) - revenue@after(last 2 months)"}})
@case({"measures": ["revenue"], "by": ["agency", "month"], "as_of": "2026-04-04", "filters": {"acq_agency": {"empty": True}}})
@case({"measures": ["daily_revenue"], "by": ["agency"], "as_of": "2026-04-04", "filters": {"and": [{"acq_agency": {"empty": True}}]}})
# alone, a measure whose windows end at each of its days makes no row where groups are merged: the rows are those without its windows, the values its own (the
# reference took the values of those rows too, and answered what is refused under a shift that merges days)
@case({"measures": ["moving_revenue"], "by": ["country"], "as_of": "2026-05-08", "period": ["2026-03-10", "2026-05-27"]})
@case({"measures": ["moving_revenue@shift(-1, month)"], "by": ["stage_month"], "as_of": "2026-05-08", "period": ["2026-03-10", "2026-05-27"], "anchor": "signup"})
@case({"measures": ["moving_revenue@shift(-1, month)@total(channel)"], "by": ["month", "channel"], "as_of": "2026-05-12", "fill": False})     # alone: refused
@sharded(min_group_requests)
def test_min_group_agrees_with_reference(dirty, dirty_backend, data, req):
    compare(dirty, dirty_backend, data, req, (MIN_GROUP_MODEL, MIN_GROUP_REF))


@st.composite
def others_requests(draw):
    """Requests with the row of everything `limit` leaves out, on the plain model: those of the merged small groups, but the merge told by rank."""
    req = draw(min_group_requests())
    req.pop("having", None)
    req |= {"others": True, "limit": draw(st.integers(1, 4))}
    if not any(d in DIFF_MODEL.dimensions for d in req["by"]):       # what is left out are values of a dimension
        req["by"] = [*req["by"][:1], draw(st.sampled_from(["country", "channel", "category", "segment", "plan_then"]))]
        sort_kept(req)
    if "sort" not in req or draw(st.booleans()):       # by a measure of the request, as such a list is asked
        req["sort"] = [draw(st.sampled_from(req["measures"])), draw(st.sampled_from(["desc", "desc", "asc"]))]
    return req


# the top two channels of the whole period in each month, with the shares of the rest: `revenue@total(channel)` has its value in the row is_other
@case({"measures": ["revenue", "buyers", "s"], "by": ["month", "channel"], "as_of": "2026-04-30", "sort": ["revenue", "desc"], "limit": 1, "others": True, "totals": True,
       "formulas": {"s": "revenue / nullif(revenue@total(channel), 0)"}})
# the time a ticket holds, cut by the plan of each day and met through a bridge: once in the merged row
@case({"measures": ["orders", "ticket_hours", "covered_hours", "longest_stretch"], "by": ["segment", "plan_then"], "as_of": "2026-04-30",
       "period": ["2026-02-01", "2026-04-15"], "sort": ["orders", "desc"], "limit": 1, "others": True})
# by a dimension through a bridge: a row in two of the categories left out counts once
@case({"measures": ["revenue", "orders", "events_n"], "by": ["category"], "as_of": "2026-04-30", "sort": ["events_n", "desc"], "limit": 1, "others": True})
# a capped row in two of the groups left out, through a bridge: once, with the larger of its two factors (the engine counted it with each, the reference with the first met)
@case({"measures": ["orders@orders_capped", "aov_mix@cheap_d30@orders_capped", "orders"], "by": ["channel", "segment"], "as_of": "2026-03-10", "others": True, "limit": 1,
       "sort": ["orders", "desc"]})
# a sampled measure by none of the merged keys beside the row of the others: its cell's entities are those of the rows (the reference failed on them)
@case({"measures": ["cash@DAY29+@shift(-2, day)@by(status)", "held_times.bought@de"], "by": ["segment"], "as_of": "2026-04-10", "period": ["2026-02-26", "2026-04-20"],
       "others": True, "limit": 3, "sample": 1, "sort": ["cash@DAY29+@shift(-2, day)@by(status)", "desc"], "totals": True})
# a duration of overlapping rows beside `others` over a bridge: the seconds of a union stood twice in the rows, a name PostgreSQL calls ambiguous (24 Dec 2026)
@case({"measures": ["orders", "ticket_hours", "covered_hours", "longest_stretch"], "by": ["segment", "plan_then"], "as_of": "2026-04-30", "period": ["2026-02-01", "2026-04-15"],
       "sort": ["orders", "desc"], "limit": 1, "others": True})
@sharded(others_requests)
def test_others_agree_with_reference(dirty, dirty_backend, data, req):
    compare(dirty, dirty_backend, data, req)


@st.composite
def shown_requests(draw):
    """Requests whose totals row counts the rows shown alone, cut by `limit`, by the `having` drawn or by both; not by the keys it is refused with."""
    req = draw(min_group_requests())
    req.pop("subtotals", None)
    req["by"] = [d for d in req["by"] if not d.startswith(("cohort_", "life_")) and d not in DIFF_MODEL.steps and d not in DIFF_MODEL.axes] or ["country"]
    sort_kept(req)
    req["totals"] = "shown"
    if "having" not in req or draw(st.booleans()):
        req["limit"] = draw(st.integers(1, 5))
    if "sort" not in req or draw(st.booleans()):
        req["sort"] = [draw(st.sampled_from(req["measures"])), draw(st.sampled_from(["desc", "desc", "asc"]))]
    return req


# buyers of two channels shown counted once, the whales ranked over every channel, a share of the whole
@case({"measures": ["revenue", "buyers", "revenue@no_whales", "s", "median_customer"], "by": ["channel"], "as_of": "2026-04-30", "sort": ["revenue", "desc"], "limit": 2,
       "totals": "shown", "formulas": {"s": "revenue / nullif(revenue@total, 0)"}})
# cells of a month and a category (a bridge): a row in two of them once; no row passes `having`: the row is there, its sums 0
@case({"measures": ["revenue", "orders", "aov"], "by": ["month", "category"], "as_of": "2026-04-30", "having": {"orders": {"gt": 20}}, "totals": "shown"})
@case({"measures": ["revenue", "orders", "aov"], "by": ["country"], "as_of": "2026-04-30", "having": {"orders": {"lt": 0}}, "totals": "shown"})
# by a dimension over dimensions, which has a value over empty ones: the row was there twice
@case({"measures": ["revenue"], "by": ["same_channel"], "as_of": "2026-04-16", "limit": 5, "totals": "shown"})
# a nested measure per day under a trim: the days whose rows only the trim of the whole request leaves out are no groups (the reference kept them, as 0)
@case({"measures": ["spent_day@known_no_whales@life(0, 2)", "daily_revenue@known_no_whales@life(0, 2)", "mrr"], "by": ["stage_month"], "as_of": "2026-05-07",
       "having": {"mrr": {"not": [0]}}, "limit": 4, "totals": "shown", "sort": ["mrr", "desc"]})
# days of a state counted before the shift, by none of the keys: the value of the rows is that of their total (the reference refused it as merged)
@case({"measures": ["mrr_day@parallel(-1, month)@by(month, channel)", "orders"], "by": ["spent_bins", "wallet_then"], "as_of": "2026-05-12", "totals": "shown",
       "fill": False, "limit": 5, "sort": ["orders", "desc"]})
# a sampled measure that lifts `period` is empty in the total of the rows shown and in the row of the others: no entity stands there, so is_few_sampled is true
# (the reference counted the entities of the rows above and said false; 31 Dec 2026)
@case({"measures": ["tz_viewers@ignore(period, country)"], "by": ["wallet_then", "stage_month"], "as_of": "2026-04-12", "period": "last fiscal_quarter", "sample": 0.5,
       "totals": "shown", "limit": 4, "sort": ["tz_viewers@ignore(period, country)", "desc"]})
@case({"measures": ["orders", "orders@ignore(country)"], "by": ["country"], "as_of": "2026-04-12", "filters": {"country": ["DE", "FR", "PL"]}, "sample": 0.5,
       "totals": "shown", "limit": 2, "sort": ["orders", "desc"]})
@case({"measures": ["orders@ignore(period)"], "by": ["country"], "as_of": "2026-04-12", "period": ["2026-02-01", "2026-03-31"], "sample": 0.5, "others": True, "totals": True,
       "limit": 2, "sort": ["orders@ignore(period)", "desc"]})
@sharded(shown_requests)
def test_totals_of_the_rows_shown_agree_with_reference(dirty, dirty_backend, data, req):
    compare(dirty, dirty_backend, data, req)


def test_min_group_agrees_where_the_inner_statement_writes_its_own_small(dirty, data, monkeypatch):
    """Oracle's inner statement of a nested measure writes the CTE `small` itself (Dialect.outer_small): the same on
    DuckDB, so that the rule is tested without Oracle. Its `small` is the answer's, told on the rows `fill` adds too."""
    from conftest import Backend

    from maratus.dialect import DuckDB
    monkeypatch.setattr(DuckDB, "outer_small", False)
    compare(dirty, (Backend("duckdb", dirty), {}), data, OWN_SMALL, (MIN_GROUP_MODEL, MIN_GROUP_REF))
    compare(dirty, (Backend("duckdb", dirty), {}), data, {**OWN_SMALL, "measures": ["arppu_gap", "median_aov", "orders"], "sort": ["orders", "desc"], "limit": 1, "others": True})
    compare(dirty, (Backend("duckdb", dirty), {}), data, {**OWN_SMALL, "measures": ["arppu_gap", "median_aov", "orders"], "sort": ["orders", "desc"], "limit": 3, "totals": "shown"})


@pytest.fixture()
def dirty_lake(tmp_path_factory):
    """The dirty tables in a DuckLake catalog `lake`: snapshot `before` as loaded, then one transaction that changes and
    deletes orders, deletes events and moves customers to another country. (connection, {snapshot: (cursor, Data)}:
    a cursor that reads copies of the tables as at that snapshot, for the reference; the names of the tables)."""
    import duckdb
    from conftest import DATA
    con = duckdb.connect()
    try:
        con.execute("INSTALL ducklake")
        con.execute("LOAD ducklake")
    except duckdb.Error as e:
        con.close()
        pytest.skip(f"the DuckDB extension ducklake cannot be installed or loaded here ({e}); time travel is not tested")
    folder = tmp_path_factory.mktemp("dirty_lake")
    con.execute(f"ATTACH 'ducklake:{(folder / 'meta.duckdb').as_posix()}' AS lake (DATA_PATH '{(folder / 'files').as_posix()}')")
    con.execute("CREATE SCHEMA memory.shop")
    con.execute(f"USE memory.shop; {DATA}; {DIRT}")
    tables = [t for (t,) in con.execute("SELECT table_name FROM duckdb_tables() WHERE database_name = 'memory' AND schema_name = 'shop'").fetchall()]
    for t in tables:
        con.execute(f"CREATE TABLE lake.{t} AS FROM memory.shop.{t}")
    before = con.execute("SELECT id FROM lake.current_snapshot()").fetchone()[0]
    con.execute("BEGIN")
    con.execute("UPDATE lake.orders SET amount = amount * 2 WHERE order_id % 7 = 0")
    con.execute("DELETE FROM lake.orders WHERE order_id % 11 = 0")
    con.execute("DELETE FROM lake.events WHERE customer_id % 5 = 0")
    con.execute("UPDATE lake.customers SET country = 'FR' WHERE customer_id % 6 = 0")
    con.execute("COMMIT")
    after = con.execute("SELECT id FROM lake.current_snapshot()").fetchone()[0]
    at = {}
    for v in (before, after):
        con.execute(f"CREATE SCHEMA memory.v{v}")
        for t in tables:
            con.execute(f"CREATE TABLE memory.v{v}.{t} AS FROM lake.{t} AT (VERSION => {v})")
        cur = con.cursor()
        cur.execute(f"USE memory.v{v}")
        at[v] = (cur, Data(REF_MODEL, cur))
    con.execute("USE memory.main")
    yield con, at, tables
    for cur, _ in at.values():
        cur.close()
    con.close()


@st.composite
def snapshot_requests(draw):
    """Requests at one of two snapshots: 0 the first, 1 the second (the test reads its number from the catalog)."""
    return {**draw(requests()), "snapshot": draw(st.integers(0, 1))}


SNAPSHOT_CASES = [
    {"measures": ["revenue", "buyers", "arpu@D7", "events_n"], "by": ["month", "country"], "as_of": "2026-04-30", "snapshot": 0},
    {"measures": ["revenue@no_whales", "new_customers", "median_aov"], "by": ["customer_aov"], "as_of": "2026-04-30", "snapshot": 1, "totals": True},
]


@pytest.mark.parametrize("shard", range(parts(EXAMPLES)))
def test_snapshots_agree_with_reference(dirty_lake, shard):
    """`snapshot` (DuckDB, DuckLake's time travel): the answer at each of two snapshots is the reference's on the tables as
    they were at it; the other databases refuse it (test_snapshot.py)."""
    from conftest import Backend

    def run(dirty_lake, req):
        con, at, tables = dirty_lake
        version = sorted(at)[req["snapshot"]]
        cur, data = at[version]
        compare(cur, (Backend("duckdb", con), {t: f"lake.{t}" for t in tables}), data, {**req, "snapshot": version})
    run_part(run, "test_snapshots_agree_with_reference", snapshot_requests(), SNAPSHOT_CASES, EXAMPLES, shard, parts(EXAMPLES), dirty_lake)


@st.composite
def approximate_requests(draw):
    """Requests with approximate distinct counts; no sample, and the guards off: a value near a threshold may fall on either side of it once
    approximated. So `having`, `sort` and `limit` stay only where what they read is exact: on keys and on measures without a distinct count."""
    req = draw(requests())
    req.pop("sample", None)
    formulas = req.get("formulas") or {}

    def exact(name: str) -> bool:
        if name in req["by"]:
            return True
        try:
            return _approximated(name, formulas) == "exact"
        except Refused:
            return False
    if not all(map(exact, req.get("having") or {})):
        req.pop("having")
    if "sort" not in req or not all(exact(c) for c, _ in sort_items(req["sort"])):
        req.pop("sort", None)
        req.pop("limit", None)
    if req.get("totals") == "shown" and not {"having", "limit"} & req.keys():
        req["totals"] = True
    return {**req, "approximate": True, "guards": False}


def _approximated(name: str, formulas: dict) -> str:
    """How a requested measure reads approximate distinct counts: "count" (it is one, alone or nested), "reads" (a
    formula, a share, a comparison or a trim over one: empty where the exact one is), "any" (a payback, which may reach
    its target at another row; a score, empty where the exact counts do not spread at all and the approximate ones do) or "exact"."""
    from dataclasses import replace

    from reference import Measure, Resolver
    model = replace(REF_MODEL, measures={**REF_MODEL.measures, **{n: Measure(n, expr=t) for n, t in formulas.items()}})
    node = Resolver(model, (START, START), START).ref(name)       # the kind of a reference does not depend on the dates
    one, reads = distinct_counts(node)
    if one:
        return "count"
    if reads and any(f in formulas.get(name.split("@")[0], "") for f in ("payback(", "anomaly(", "zscore(", "expected(", "expected_low(", "expected_high(")):
        return "any"
    return "reads" if reads else "exact"


def distinct_counts(node) -> tuple[bool, bool]:
    """(is the node one distinct count, alone or nested; does it read one anywhere: a formula, a trim's ranking)."""
    def under(n) -> bool:
        match n[0]:
            case "inst":
                i = n[1]
                return REF_MODEL.measures[i.measure].agg == "count_distinct" or bool(i.trim and under(("inst", i.trim[1])))
            case "nest":
                return under(n[3]) or bool(n[2].trim and under(("inst", n[2].trim[1])))
            case "compare":
                return under(n[2]) or under(n[3])
            case "share" | "guard":
                return under(n[1]) or under(n[2])
        return any(under(p) for _, _, p in n[2])
    return node[0] == "inst" and REF_MODEL.measures[node[1].measure].agg == "count_distinct", under(node)


@case({"measures": ["buyers", "customer_days", "f1", "campaigns_used@paid"], "by": ["month"], "as_of": "2026-04-30", "approximate": True, "guards": False,
       "formulas": {"f1": "revenue / nullif(buyers, 0)"}})
# pg_duckdb: a date plus a difference of dates (BIGINT in DuckDB) by a shift of retail years; DuckDB alone can run it here
@case({"measures": ["customer_days@share(shift(-1, retail_year))"], "by": [], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup",
       "guards": False, "approximate": True})
# the current side of @delta of a nested measure over a formula, its rows up to as_of (the weeks after it were read: 0.0 against 17.69)
@case({"measures": ["aov_week@de@delta(1, week)"], "by": ["orders_not_vip", "cohort_fiscal_quarter"], "as_of": "2026-01-18",
       "filters": {"and": [{"order_pairs": [2]}]}, "approximate": True, "guards": False})
# a state partitioned by a dimension from a measure (big_spender: spent > 1500): Trino computes the CTE of the sums
# again at each reading, in another order, and a customer's +1 and -1 fell on two sides of the edge (basic_mrr 215..288
# against 264); the dimension's value is rounded to 6 places now
@case({"measures": ["max_channel_spend@life(0, 2)", "big_orders@shift(-2, day)@vip", "avg_subscriptions@life(0, 2)", "session_purchase.viewed", "f1@big_spender"],
       "by": ["order_pairs"], "as_of": "2026-04-23", "period": ["2026-04-11", "2026-04-26"], "filters": {"country": {"empty": True}}, "totals": True,
       "formulas": {"f1": "round(basic_mrr / 9.7, 5)"}, "approximate": True, "guards": False})
# a comparison over a distinct count: its interval took a boolean from a boolean
@case({"measures": ["f1@not_vip"], "by": [], "as_of": "2026-05-04", "filters": {"visit_aov": [100]}, "approximate": True, "guards": False,
       "formulas": {"f1": "round(cohort_held@last(7, day), 9) BETWEEN 20.5 AND round(retention@share(life(1, 3)), 9)"}})
# a score of approximate counts: the exact ones had no spread (empty), the approximate ones had (22 Dec 2026)
@case({"measures": ["median_recent@relative_change(-1, quarter)@known_no_whales", "cac@share(last(2, week))", "f1@eu"], "by": ["week"], "as_of": "2026-04-06",
       "period": ["2026-01-20", "2026-04-06"], "filters": {"first_plan": {"empty": False}}, "formulas": {"f1": "anomaly(buyers, 3, 1.2, mad, below)"},
       "approximate": True, "guards": False})
# the guards off in the groups of a nested measure and under another anchor, for a trim by a measure with a guard (the reference ranked there with it)
@case({"measures": ["median_aov_status@delta(-1, period)@no_top_loyal@total(acq_channel)", "loyal_revenue@loyal_capped@anchor(signup)", "cash"], "by": ["acq_agencies__agency"],
       "as_of": "2026-05-05", "period": "last retail_quarter", "totals": True, "approximate": True, "guards": False})
@sharded(approximate_requests)
def test_approximate_counts_agree_within_their_error(dirty, dirty_backend, data, req):
    """`approximate`: the same rows as the reference's exact answer; a distinct count within the error the databases
    document (about 2 % for SQL Server and Trino, a few percent for DuckDB and Oracle; DuckDB's HyperLogLog was 14 % off
    on a count of 7 and 9 % on 22 in the test data): 3 plus 12 % of the exact count; a measure that reads one empty
    where the reference's is; every other measure exact. The columns of the sketches' errors: an exact measure's value
    twice, any other's around its value or empty."""
    compare_approximate(dirty, dirty_backend, data, req)


def mixes_units(req, e):
    """Whether the engine refused a drawn formula that adds or compares two units (a share and seconds): right to refuse
    (SEMANTICS, the units of a formula; tests/test_units.py), and the reference knows no units, it reads the numbers."""
    return bool(req.get("formulas")) and "only equal units" in str(e)


def compare_approximate(dirty, dirty_backend, data, req):
    try:
        want = Evaluator(REF_MODEL, dirty, data).answer(req)
    except Refused:
        want = None
    b, tables = dirty_backend
    try:
        compiled = Engine(DIFF_MODEL, tables=tables, dialect=b.name).compile(req)
    except (QueryError, ModelError) as e:
        assert want is None or mixes_units(req, e), f"the engine refuses ({e}), the reference answers"
        return
    assert want is not None, "the reference refuses, the engine answers"
    try:
        got = b.query(compiled.sql)
    except TooManyStages as e:
        warnings.warn(f"{b.name} refused a request: {e}", stacklevel=1)
        reject()
    width, flags = len(req["by"]), len(compiled.flags)
    got, want = order(got, width, flags), order(want, width, flags)
    assert len(got) == len(want), f"rows: engine {len(got)}, reference {len(want)}\n{compiled.sql}"
    formulas = req.get("formulas") or {}
    kinds = [_approximated(m, formulas) for m in req["measures"]]
    ends = width + len(kinds)         # after the measures: the low and the high end of each
    for whole, w in zip(got, want):
        g = (*whole[:ends], *whole[ends + 2 * len(kinds):])
        for m, kind in enumerate(kinds):
            a, low, high = whole[width + m], whole[ends + 2 * m], whole[ends + 2 * m + 1]
            if kind == "exact":
                assert same(low, a) and same(high, a), f"{req['measures'][m]}: {a} between {low} and {high}\n{compiled.sql}"
            else:
                assert (low is None) == (high is None) and (low is None or a is None or same(low, a) or same(high, a) or low <= a <= high), \
                    f"{req['measures'][m]}: {a} not between {low} and {high}\n{compiled.sql}"
        for j, (a, e) in enumerate(zip(g, w, strict=True)):
            m = j - width
            if not 0 <= m < len(kinds) or kinds[m] == "exact":
                assert same(a, e, near=nearly(req)), f"\nengine:    {g}\nreference: {w}\n{compiled.sql}"
            elif kinds[m] == "count":
                assert (a is None) == (e is None) and (e is None or abs(float(a) - float(e)) <= 3 + 0.12 * abs(float(e))), \
                    f"{req['measures'][m]}: {a} against {e}\nengine:    {g}\nreference: {w}\n{compiled.sql}"
            elif kinds[m] == "reads":
                assert (a is None) == (e is None), f"{req['measures'][m]}: empty in one answer only\nengine:    {g}\nreference: {w}\n{compiled.sql}"


def compare(dirty, dirty_backend, data, req, models=(DIFF_MODEL, REF_MODEL)) -> str:
    """The engine's answer to a request on a backend against the reference's; `models`: the model and the reference's copy.
    Returns what became of it, for `hypothesis.event`: "refused" by both, or "compared"."""
    ev = Evaluator(models[1], dirty, data)
    try:
        want = ev.answer(req)
    except Refused:
        want = None
    try:
        b, tables = dirty_backend
        compiled = Engine(models[0], tables=tables, dialect=b.name).compile(req)
    except (QueryError, ModelError) as e:
        assert want is None or mixes_units(req, e), f"the engine refuses ({e}), the reference answers"
        return "refused"
    assert want is not None, "the reference refuses, the engine answers"
    try:                                  # the statement run sends: the answer with its filter values probed (probe.py)
        got = b.query(compiled.probe.sql) if compiled.probe is not None else b.query(compiled.sql)
    except TooManyStages as e:            # Trino's limit of its server, said in the warnings of the run, not a difference
        warnings.warn(f"{b.name} refused a request: {e}", stacklevel=1)
        reject()
    if compiled.probe is not None:        # its rows in its order, without the probe's columns (nor its own row, without rows)
        got = list(compiled.probe.split(len(compiled.columns), got)[0])
    width = len(req["by"])
    flags = len(compiled.flags)
    if "sort" in req or "limit" in req:
        in_order(got, want, ev, req, flags, compiled.sql)
        return "compared"
    got, want = order(got, width, flags), order(want, width, flags)
    assert len(got) == len(want), f"rows: engine {len(got)}, reference {len(want)}\n{compiled.sql}"
    rel = 1e-7 if "log_linear" in str(req.get("formulas")) else 1e-9        # a line through logarithms raised again: the last bits of a sum in another order, magnified
    for g, w in zip(got, want):
        assert all(same(a, b, rel, nearly(req)) for a, b in zip(g, w)), f"\nengine:    {g}\nreference: {w}\n{compiled.sql}"
    return "compared"


def in_order(got, want, ev, req, flags, sql):
    """With `sort` or `limit`: the engine's rows, in the engine's order, are the reference's (`want`, cut by `limit`), in
    an order the reference allows: its own, but for rows next to each other whose sort values are fractional numbers
    equal to their last bits (`ev.ties`: a sum in another order may swap them, and `limit` may cut between them)."""
    width, shown = len(req["by"]), len(req["measures"]) * (3 if "sample" in req else 1)

    def ident(r):                     # the keys and the flags after the measures (is_forecast, is_other, is_estimate, the total flags)
        return (*r[:width], *r[width + shown:])
    where = {}
    for n, r in enumerate(ev.uncut):
        where.setdefault(ident(r), n)
    at = []
    for g in got:
        n = where.get(ident(g))
        assert n is not None, f"engine row {g} is not a row of the reference's answer\n{sql}"
        assert all(same(a, b, near=nearly(req)) for a, b in zip(g, ev.uncut[n])), f"\nengine:    {g}\nreference: {ev.uncut[n]}\n{sql}"
        at.append(n)
    assert len(set(at)) == len(at), f"a row twice in the engine's answer\n{sql}"
    assert all(ev.ties[a] <= ev.ties[b] for a, b in itertools.pairwise(at)), \
        f"order: engine {[ident(g) for g in got]}\nreference {[ident(w) for w in want]}\n{sql}"
    wanted = {where[ident(w)] for w in want}
    if set(at) != wanted:             # the limit cut between rows tied to their last bits: allowed there only
        apart = set(at) ^ wanted
        tied = [n for n in apart if not (flags and any(ev.uncut[n][len(ev.uncut[n]) - flags:]))]
        assert tied and all(ev.ties.count(ev.ties[n]) > 1 for n in tied), \
            f"rows: engine {sorted(map(str, (ident(ev.uncut[n]) for n in at)))}\nreference {sorted(map(str, map(ident, want)))}\n{sql}"



@st.composite
def marked_requests(draw):
    """Requests of every kind for the model whose facts have a watermark, half of them as of a day after the last days
    of data (11 April to 10 May), so that what is known ends before as_of."""
    req = draw(st.sampled_from([requests, window_requests, triangle_requests, nested_requests, sampled_requests]).flatmap(lambda s: s()))
    return draw(after_the_marks(req))


@st.composite
def after_the_marks(draw, req: dict) -> dict:
    """The request, half of the time as of a day after the last days of data of the model with watermarks."""
    if draw(st.booleans()):
        return {**req, "as_of": str(START + dt.timedelta(days=draw(st.integers(95, DAYS + 30))))}
    return req


# review 1 (9 Dec 2026): the cells of a triangle, the survival curve and the projection read as_of, not the last day of
# the orders (March's month 1 of life was shown lived, as 0); complete(x) was true for cohorts not lived by then
@case({"measures": ["orders", "buyers", "f1", "f2"], "by": ["cohort_month", "life_month"], "as_of": "2026-06-30",
       "formulas": {"f1": "survival(buyers)", "f2": "projected(buyers)"}})
@case({"measures": ["revenue@D30", "new_customers", "f1"], "by": ["cohort_month"], "as_of": "2026-06-30", "formulas": {"f1": "complete(revenue@D30)"}})
# ... a forecast started after as_of and fitted the part of April the orders have as a whole month; a score read it
@case({"measures": ["orders", "f1", "f2"], "by": ["month"], "period": ["2026-01-01", "2026-06-30"], "as_of": "2026-06-30",
       "formulas": {"f1": "forecast(orders, 2, linear)", "f2": "zscore(orders, 3)"}})
# ... {as_of} in a measure's `where` was the request's day: the 20 days before it held no order (late_orders 0)
@case({"measures": ["late_orders", "late_orders@lapsed", "orders"], "by": ["channel"], "as_of": "2026-06-30"})
# two facts with their own last days: a cell is there once one of them has lived it, and is empty for the other
@case({"measures": ["buyers", "viewers", "spend", "f1"], "by": ["cohort_month", "life_week"], "as_of": "2026-05-20",
       "formulas": {"f1": "projected(buyers) / nullif(projected(viewers), 0)"}})
# dimensions from measures count an entity as lived by the last day of its measure's fact
@case({"measures": ["new_customers", "revenue"], "by": ["orders_d7", "paid_orders_d7"], "as_of": "2026-05-20"})
# a fact with no link to the step of life (spend under roas) makes no cell: its later last day does not add a row
@case({"measures": ["roas", "f1"], "by": ["cohort_month", "life_fortnight"], "as_of": "2026-06-12", "formulas": {"f1": "survival(revenue, new_customers)"}})
# the rows come from the measure without @by (it has no rows by the step itself): its fact's last day lives the cells
@case({"measures": ["subscribers_at_start@by(cohort_month, acq_channel)", "any_buy.bought"], "by": ["life_day", "cohort_month"], "as_of": "2026-06-18"})
# an hour as a key of inner statements with no rows: typed as text ("UNION types bigint and text cannot be matched")
@case({"measures": ["top_segment", "aov_week@D14@acq_paid@share(orders_capped)", "retention@anchor(first_order)@to_date(retail_month)@DAY1", "tz_events"],
       "by": ["tz_hour", "signup_d7"], "as_of": "2026-05-17", "period": ["2026-02-13", "2026-05-03"]})
# a life window and windows with watermarks: SQL Server computed the fact's last day of data again for every row that
# read it in a condition (over 30 s; the day joined once, dialect_mssql_plans._marks_joined)
@case({"measures": ["tips_each@total(lifecycle_week)@two_paid@to_date(month)", "paid_share@was_big@D30@last(7, day)", "cac@last(1, quarter)"],
       "by": ["retail_week", "cohort_week"], "as_of": "2026-05-10", "filters": {"channel": {"in": ["organic"]}, "visit_aov": [100]}, "totals": True,
       "sort": ["cohort_week", "asc"]})
@case({"measures": ["avg_aov", "strict_cart.carted", "tz_viewers", "arpu"], "by": ["life_day", "month"], "as_of": "2026-06-29", "period": "last year",
       "anchor": "signup", "totals": True})
@case({"measures": ["late_orders@was_big@lapsed@last(1, fiscal_quarter)", "orders_d30_each@not_vip@vip@last(7, day)", "arppu_gap@to_date(year)"],
       "by": ["acq_agency", "agency"], "as_of": "2026-06-07", "subtotals": ["acq_agency"]})
# pg_duckdb and `limit` (Q, 12 Dec 2026): DuckDB copied a CTE read twice into its readers under the LIMIT, and pg_duckdb
# could not copy its scan of a PostgreSQL table ("pgduckdb_postgres_scan does not exist"; dialect_postgres._limit_outside)
@case({"measures": ["cac@last(1, fiscal_quarter)", "cac@to_date(retail_month)", "cac@DAY2+@last(1, fiscal_quarter)"], "by": [], "as_of": "2026-01-11",
       "cohort": "last 7 days", "filters": {"acq_channel": {"in": ["paid"]}}, "limit": 2})
# a window of a fact with a watermark by a cohort key, and over a life window with a `cohort` that starts after the last
# day of data: empty there as every measure of the fact is, not 0 (the engine held a window to its calendar keys only)
@case({"measures": ["orders@last(1, fiscal_quarter)", "orders", "orders_d30_each@last(1, fiscal_quarter)", "median_aov@last(1, fiscal_quarter)"],
       "by": ["cohort_week"], "as_of": "2026-05-09", "cohort": ["2026-03-20", "2026-05-02"]})
@case({"measures": ["orders@life(0, 29)@last(1, fiscal_quarter)", "orders_d30_each@last(1, fiscal_quarter)"], "by": [], "as_of": "2026-05-09",
       "cohort": ["2026-04-26", "2026-05-02"]})
# a trim by a state in a window, shifted forward, as the differential test found it (d13, 12 Dec 2026): ranked on the
# window's last day, read a retail week ahead
@case({"measures": ["refunded_amount@shift(1, retail_week)@no_top_mrr@to_date(year)"], "by": [], "as_of": "2026-05-02",
       "period": ["2026-03-27", "2026-05-17"], "guards": False})
# the cells of a triangle come from the measures that make its rows (d13, 12 Dec 2026): a measure that only gives values
# to them (the spend of the sign-up cohorts by status, known later than the orders; the cohort size of another anchor)
# adds no cell (the reference counted its last day: 21 rows against 17); when every measure is counted outside the
# breakdown, from the same measures without that, where they make rows
@case({"measures": ["spend@anchor(signup)@by(status)", "roas@total(channel, cohort_month)"], "by": ["cohort_week", "life_month"], "as_of": "2026-06-09"})
@case({"measures": ["signed_up@anchor(signup)@total", "revenue@total"], "by": ["cohort_week", "life_month"], "as_of": "2026-06-09"})
# ... and a measure over every cohort (@total(cohort_day)) is judged by the cell of its row: empty where the row's cohort
# has not lived the step by the measure's own last day (26 March's third week, orders known up to 14 April), its value
# elsewhere (the engine judged it by the keys it keeps: empty in every third week; the reference emptied one of another
# anchor by the keys of its inner answer)
@case({"measures": ["new_subscriptions", "revenue@total(cohort_day)", "revenue@anchor(signup)@total(cohort_day)"],
       "by": ["cohort_day", "life_week"], "as_of": "2026-06-09", "cohort": ["2026-03-20", "2026-04-01"]})
# ... and its value adds up the cohorts that have lived the step, each judged on its own (it was 0 until the youngest
# had): a state, a measure of another anchor and a nested one over a formula alike, also on facts with watermarks
@case({"measures": ["mrr@total(cohort_month)", "revenue@anchor(signup)@total(cohort_month)", "median_aov@total(cohort_month)", "new_subscriptions"],
       "by": ["cohort_month", "life_month"], "as_of": "2026-06-09"})
# the average cohort (per: cohort_month) as of a day after the last days of data: a cohort is old enough by its facts' last
# days; by a step of life each cohort is judged in its own cell (the row's cohorts together had lived no step: empty)
@case({"measures": ["cohort_arpu", "arpu@D30", "best_cohort"], "by": ["country"], "as_of": "2026-05-25", "totals": True})
@case({"measures": ["cohort_arpu", "arpu@D30", "cohort_orders"], "by": ["cohort_month"], "as_of": "2026-05-25"})
@case({"measures": ["cohort_best_week", "cohort_orders"], "by": ["life_month"], "as_of": "2026-05-25"})
# two grains of the cohort date filled with the pairs a day makes, past the last days of data
@case({"measures": ["orders", "new_customers"], "by": ["cohort_month", "cohort_week", "month"], "cohort": ["2026-03-20", "2026-05-20"],
       "period": ["2026-04-20", "2026-06-10"], "as_of": "2026-05-25"})
@case({"measures": ["cohort_orders", "orders"], "by": ["cohort_week", "cohort_month", "life_month"], "cohort": ["2026-02-01", "2026-05-20"], "as_of": "2026-05-25"})
# ClickHouse, TOO_MANY_QUERY_PLAN_OPTIMIZATIONS on this model too: windows by day and fiscal quarter, with subtotals
# (12 578 of 10 000; 14 Dec 2026)
@case({"measures": ["tips@to_date", "earned_per_new@total(stage_month)@to_date(fiscal_year)", "aov@known_no_whales@last(2, retail_week)"],
       "by": ["day", "fiscal_quarter", "orders_acq"], "as_of": "2026-03-20", "period": ["2026-01-08", "2026-05-31"], "anchor": "first_order",
       "timezone": "Pacific/Auckland", "formulas": {"f1": "forecast_high(orders, 1, linear)"}, "subtotals": ["fiscal_quarter"]})
# the reference refused it, the engine answered: no measure makes rows (both windowed), and the nested measure's own
# measures, trimmed by mrr (a fact of intervals) by a lifecycle, are empty in its inner answer by status (subscriptions
# has no link to it), so not refused; the reference judged them by `by` alone (14 Dec 2026)
@case({"measures": ["median_status@no_top1@last(7, day)", "median_aov_status@no_top_mrr@last(1, quarter)"], "by": ["lifecycle_month"],
       "as_of": "2026-04-17", "anchor": "signup", "totals": True})
# whole months moved (`parallel`) in a request as of a day inside a month: the total row counted the moved rows of the
# month as_of cuts past the last day known, 181 where 169 are known; every instance's days end by as_of now (16 Dec 2026)
@case({"measures": ["aov_week@shift(1, retail_week)", "avg_aov", "cohort_orders@parallel(-1, month)"], "by": ["kept_orders", "plan"],
       "as_of": "2026-02-08", "timezone": "Asia/Kolkata", "totals": True, "fill": False})
# a drawn formula that compares a share with seconds: the engine refuses it, the units differ (21 Dec 2026)
@case({"measures": ["refunds@to_date(year)", "new_customers@last(2, week)"], "by": [], "as_of": "2026-04-11", "period": "this retail_year",
       "formulas": {"f1": "round(aov_mix@share(lifecycle_week), 9) BETWEEN 20.5 AND round(held_times.seconds, 9)"}})
@sharded(marked_requests)
def test_facts_with_a_watermark_agree_with_reference(dirty, dirty_backend, data, req):
    marked = marked_data(dirty)
    marked.bound()                 # this Data is the module's too: bounded as the fixture's is
    compare(dirty, dirty_backend, marked, req, (MARKED_MODEL, MARKED_REF))


@st.composite
def data_requests(draw):
    """(a request, whether of the model whose facts have a watermark)."""
    return draw(st.sampled_from([requests, window_requests, nested_requests]).flatmap(lambda s: s())), draw(st.booleans())


# as_of: data (23 Dec 2026): the day only, since an answer as of a day is compared above; a dimension from a measure and a first value,
# read by the breakdown, a condition of a modifier, a filter one measure ignores
@case(({"measures": ["revenue"], "by": ["orders_d7", "first_channel"]}, True))
@case(({"measures": ["spend", "orders@lapsed"], "by": []}, True))
@case(({"measures": ["spend"], "by": ["plan_then"]}, True))
# ... the price in force that a measure adds up (its prices end on 24 February): the engine did not follow the value of a measure
@case(({"measures": ["avg_order@to_date(week)", "cart_value@last(2, retail_week)", "median_aov@no_top_usd@lapsed@last(7, day)"], "by": [],
        "period": ["2026-03-26", "2026-05-01"]}, True))
@sharded(data_requests)
def test_the_last_complete_day_agrees_with_reference(dirty, dirty_backend, data, req):
    req, marked = {**req[0], "as_of": "data"}, req[1]
    model, ref, rows = (MARKED_MODEL, MARKED_REF, marked_data(dirty)) if marked else (DIFF_MODEL, REF_MODEL, data)
    rows.bound()
    try:
        ev = Evaluator(ref, dirty, rows)
        ev.read_as(req)
        want = ev.last_complete_day(req)
        got = dated_by_data(model, req, lambda sql: dirty.execute(sql).fetchall())[0]["as_of"]
    except (Refused, QueryError, ModelError):      # who refuses what is compared by the tests of the answers
        event("refused")
        return
    event(f"as of {want}")
    assert got == want.isoformat()


@st.composite
def gap_requests(draw):
    """Requests for the model whose facts have `gaps: empty`, most by a short period of days that starts before the data (2 January), with a
    measure of such a fact in front."""
    req = draw(st.sampled_from([requests, requests, window_requests, nested_requests]).flatmap(lambda s: s()))
    if draw(st.integers(0, 4)) == 0:
        return req
    first = dt.date(2025, 12, 1) + dt.timedelta(days=draw(st.integers(0, 28)))
    keys = [d for d in req["by"] if not d.endswith(("day", "week", "month", "quarter", "year"))][:1]
    kept = {k: v for k, v in req.items() if k not in ("sort", "sort_groups", "limit", "subtotals", "cohort", "fill")}      # they name the keys dropped
    mine = draw(st.sampled_from(["orders", "revenue", "new_customers", "spend", "cac", "buyers", "median_customer"])) + draw(st.sampled_from(
        ["", "", "@paid", "@de", "@total", "@total(day)", "@shift(-1, month)", "@shift(1, week)", "@parallel(-1, month)", "@delta(-1, week)", "@before(2026-01-10)",
         "@ignore(period)", "@last(7, day)", "@D7", "@anchor(signup)"]))
    return {**kept, "measures": [mine, *(m for m in req["measures"][:2] if m != mine)], "by": [draw(st.sampled_from(["day", "week", "month"])), *keys], "as_of": str(dt.date(2026, 1, 20) + dt.timedelta(days=draw(st.integers(0, 90)))),
            "period": [str(first), str(first + dt.timedelta(days=draw(st.integers(20, 60))))]}


@sharded(gap_requests)
def test_facts_with_gaps_agree_with_reference(dirty, dirty_backend, data, req):
    compare(dirty, dirty_backend, data, req, (GAPS_MODEL, GAPS_REF))


@st.composite
def feature_requests(draw):
    """Drawn requests as a table of features asks them (features.py): as of their as_of; no
    total rows, order or limit (a feature table has a row per key and date), no sample (an entity's own values)."""
    req = draw(requests())
    for k in ("totals", "subtotals", "sort", "sort_groups", "limit", "sample"):
        req.pop(k, None)
    return req


# a state read at a time of day (`at`): Trino adds no minutes to a DATE ("Cannot add hour, minutes or seconds to a date")
@case({"measures": ["open_at_7_before"], "by": ["plan_then", "period_orders", "acq_up"], "as_of": "2026-01-11", "period": "last 7 days",
       "fill": False})
# @ignore(period) in a feature table: the rows without a date are counted, as in an answer (they were left out)
@case({"measures": ["conversion@ignore(period, country)"], "by": ["account_day"], "as_of": "2026-05-04",
       "period": ["2026-01-03", "2026-04-03"], "anchor": "signup"})
# a part under @de reads the fact's CTE, which joins a dimension from a measure by country: SQL Server inlined the CTE
# into the part, folded the join on the one country to constants and its HASH hint left no plan (error 8622)
@case({"measures": ["avg_rate@share(de)"], "by": ["period_country_buyers", "orders_acq"], "as_of": "2026-02-14", "cohort": ["2026-01-30", "2026-05-01"]})
# a subscription that arrives in its customer's cohort (started before the first order, held on its eve) under a modifier's
# condition (aov_band: spent_kept > 900): the reference dropped the arrivals whenever a `where` held a start (21 Dec 2026)
@case({"measures": ["purchase_conversion", "median_category", "f1@aov_band"], "by": [], "as_of": "2026-02-10", "period": ["2026-01-06", "2026-05-20"],
       "cohort": "last week", "formulas": {"f1": "round(earned_week@total(lifecycle_week) / 9.7, 5)"}})
@sharded(feature_requests)
def test_point_in_time_agrees_with_reference(dirty, dirty_backend, data, req):
    point_in_time(dirty, dirty_backend, data, req, DIFF_MODEL)


# a feature table with `having` on a part held to one channel deep in its CTEs: the outer join to that part turned
# inner and held the answer's keys to it, and SQL Server's HASH hint on the keys' IS NOT DISTINCT FROM left no plan (8622)
@case({"measures": ["tip_share@period_busy", "spread_country", "subscribers_at_start", "order_spread@life(7, 13)@usd_big"], "by": ["campaigns__acq_channel"],
       "as_of": "2026-06-20", "anchor": "signup", "filters": {"spent_bins": {"not": [350.0005, 100.0005]}, "acq_agency": {"empty": False}}, "fill": False,
       "having": {"median_aov_status@before(2026-02-15)": {"between": [0.2505, 100.0005]}}})
# a nested measure over a life window with a window over dates, and `cohort` after the last day of data: empty, not 0
@case({"measures": ["mrr_each@anchor(first_order)", "orders_d30_each@last(1, fiscal_quarter)", "mrr_high@anchor(signup)@no_whales@de",
                    "revenue_usd@big@last(2, week)@top_country_out"], "by": [], "as_of": "2026-05-09", "period": ["2026-01-01", "2026-04-26"],
       "cohort": ["2026-04-26", "2026-05-02"]})
# a dimension from a measure in bins (period_aov: revenue / orders by 45) as an answer key: read twice on Trino, a sum's
# last bit differed between the readings and rows went missing (30 rows of 32); the dimension's value is rounded to 6 places now
@case({"measures": ["open_tickets@median_low"], "by": ["week", "retail_quarter", "period_aov"], "as_of": "2026-06-07",
       "having": {"open_tickets@median_low": {"lt": 100.0005}}})
# a key of an axis next to a part of a date: not filled between its values (the part is a key of the row's time)
@case({"measures": ["arpu@total(stage_month)@D30@to_date(fiscal_year)"], "by": ["month_of_year", "account_day"], "as_of": "2026-04-19",
       "period": ["2026-02-03", "2026-05-10"]})
@sharded(lambda: feature_requests().flatmap(after_the_marks))
def test_point_in_time_of_facts_with_a_watermark_agrees_with_reference(dirty, dirty_backend, data, req):
    marked = marked_data(dirty)
    marked.bound()
    point_in_time(dirty, dirty_backend, marked, req, MARKED_MODEL)


def test_an_anchored_reading_of_the_reference_keeps_the_instants_of_the_rows_it_shares(dirty):
    """The reference's copy of its data with another anchor shares the rows it reads; read first by it, a table with a
    zoned column had no instants in the data itself, and a funnel's minutes there were empty (found by the drawn
    requests of 16 Dec 2026, in this order within one shard)."""
    from conftest import Backend
    marked = Data(MARKED_REF, dirty)
    marked.bound()
    for req in ({"measures": ["tz_cart.minutes@anchor(signup)"], "by": [], "as_of": "2026-06-05"},
                {"measures": ["tz_cart.minutes", "max_order@anchor(signup)@after(2026-03-01)@by(status)"], "by": [], "as_of": "2026-06-05"}):
        point_in_time(dirty, (Backend("duckdb", dirty), {}), marked, req, MARKED_MODEL)


def point_in_time(dirty, dirty_backend, data, req, model):
    """A feature table of one date: the request as of that date (every fact read up to it, as in any request: SEMANTICS
    section 2), the date its first column."""
    ev = Evaluator(data.m, dirty, data)
    day = dt.date.fromisoformat(req["as_of"])
    try:
        want = ev.answer(req)
    except Refused:
        want = None
    body = {k: v for k, v in req.items() if k != "as_of"}
    try:
        b, tables = dirty_backend
        f = Engine(model, tables=tables, dialect=b.name).compile_features(body, [req["as_of"]])
    except (QueryError, ModelError) as e:
        if "forward" in str(e) or "next row" in str(e):       # reads past as_of: refused by features only
            return
        assert want is None or mixes_units(req, e), f"the engine refuses ({e}), the reference answers"
        return
    assert want is not None, "the reference refuses, the engine answers"
    try:
        rows = b.query(f.sql)
    except TooManyStages as e:            # Trino's limit of its server, as in compare
        warnings.warn(f"{b.name} refused a request: {e}", stacklevel=1)
        reject()
    assert all(r[0] == day for r in rows)
    width = len(req["by"])
    got, want = order([r[1:] for r in rows], width), order(want, width)
    assert len(got) == len(want), f"rows: engine {len(got)}, reference {len(want)}\n{f.sql}"
    for g, w in zip(got, want):
        assert all(same(a, b) for a, b in zip(g, w)), f"\nengine:    {g}\nreference: {w}\n{f.sql}"

# base measures of facts of events aggregated as the rows behind a cell can be added up again
DRILLED = sorted(n for n, x in DIFF_MODEL.measures.items() if x.base and not x.guard and not x.on and not x.funnel and x.places is None
                 and x.agg in ("sum", "count", "count_distinct", "avg", "min", "max"))


@st.composite
def drill_requests(draw):
    """A drawn request with one base measure (with modifiers, no window over dates) and nothing that orders or cuts rows."""
    req = draw(requests())
    mods = draw(st.lists(st.sampled_from(FILTERS + LIVES + TRIMS + SHIFTS + SCOPES + CUTS), max_size=2))
    for k in ("sort", "having", "limit", "min_group", "formulas", "subtotals", "sort_groups", "sample"):
        req.pop(k, None)
    return {**req, "measures": ["@".join([draw(st.sampled_from(DRILLED)), *mods])]}


def _aggregate(agg: str, values: list):
    """The rows behind a cell, aggregated as the measure aggregates them."""
    kept = [v for v in values if v is not None]
    match agg:
        case "sum":
            return sum(kept) if kept else None
        case "count":
            return len(kept)
        case "count_distinct":
            return len(set(kept))
        case "avg":
            return sum(kept) / len(kept) if kept else None
        case "min":
            return min(kept, default=None)
        case "max":
            return max(kept, default=None)
    raise AssertionError(agg)


@sharded(drill_requests)
# a trim per a visit (its rows joined by the visit, not the customer); {as_of} in a measure's condition
@case({"measures": ["avg_order@big_visits_out"], "by": [], "as_of": "2026-01-11", "filters": {"acq_agencies__agency": ["Northwind"], "and": [{"acq_agency": ["Northwind"]}]}})
@case({"measures": ["late_orders"], "by": [], "as_of": "2026-03-04", "period": "this quarter"})
@case({"measures": ["avg_order@shift(-1, period)"], "by": [], "as_of": "2026-01-11", "period": "last 7 days"})   # shift by the period's length
@case({"measures": ["orders@orders_capped"], "by": [], "as_of": "2026-01-11"})     # a capped count: each row its share, added up
# SQL Server, error 8622: the cell's `r.k1 = 'DE'` holds the country a dimension from a measure per country is joined on,
# read in the fact's CTE as `customers.country` and shown unqualified above it; the join kept its HASH hint (14 Dec 2026)
@case({"measures": ["avg_order"], "by": ["period_country_buyers", "country", "orders_d7"], "as_of": "2026-03-19", "cohort": "last day",
       "filters": {"and": [{"acq_channel": ["paid"]}]}, "totals": True, "guards": False})
def test_the_rows_behind_a_cell_add_up_to_the_reference(dirty, dirty_backend, data, req):
    rows_behind(dirty, dirty_backend, data, req, DIFF_MODEL)


# a life window by week and a step of life, `cohort` reaching past the orders' last day: the week is the cohort's, old
# enough for its step; the cell was emptied as if its cohort were the last day known (the rows behind it gave 6)
@case({"measures": ["campaigns_used@D3@D3"], "by": ["week", "life_week"], "as_of": "2026-05-25", "cohort": ["2026-02-16", "2026-05-19"]})
# the calendar (`unlinked: whole`) under a filter it cannot reach: the answer counts its days whole, the rows behind the
# cell refused them as a fact with no link (the drill's resolver was not told the request's dimensions; 16 Dec 2026)
@case({"measures": ["calendar_days@DAY6"], "by": [], "as_of": "2026-03-02", "filters": {"and": [{"plan": {"not": ["basic"], "empty": False}}]}})
# the calendar in the totals row of a breakdown it cannot reach: the rows behind the cell were asked of the calendar
# "over all of" the keys the row adds up, which the statement without those keys does not read: refused as a fact with
# no link while the cell held its days (the filter and the one under `and`, which no row passes together, do not reach it either)
@case({"measures": ["calendar_days"], "by": ["same_channel", "plan_then", "acq_up"], "as_of": "2026-05-31", "anchor": "signup",
       "filters": {"acq_agencies__agency": {"not": ["Northwind"]}, "and": [{"acq_agencies__agency": ["Northwind"]}]}, "timezone": "Europe/Berlin",
       "totals": True, "fill": False})
# a shift by whole months under a cohort reaching past as_of: the rows behind the cell gave 13 where the reference said the cell
# was empty (21 Dec 2026; the reference's cohort arrivals were fixed with the point-in-time features)
@case({"measures": ["big_orders@parallel(-1, month)"], "by": [], "as_of": "2026-05-11", "cohort": ["2026-04-29", "2026-05-21"], "anchor": "first_order"})
# a shift by whole weeks of a fact without an entity (the calendar) under a cohort: the answer cut a day's own date by the whole cohort
# window instead of the shifted days (78 where the reference counts 79; fixed 22 Dec 2026)
@case({"measures": ["calendar_days@by(status)@parallel(1, week)"], "by": [], "as_of": "2026-04-11", "cohort": ["2026-01-15", "2026-04-03"],
       "anchor": "first_order", "filters": {"status": {"not": ["refunded"], "empty": False}, "and": [{"or": [{"period_orders": [1, 2]}]}, {"plan": {"not": ["legacy", "basic"], "empty": False}},
                         {"last_status": {"not": ["completed"], "empty": False}}]}})
# a sale without the time of the till, by the hours of an axis: at the midnight of its day, as by `hour` (22 Dec 2026; the
# engine gave it no hour, the reference failed on it)
@case({"measures": ["sold_n@total(lifecycle_week)"], "by": [], "as_of": "2026-05-07", "filters": {"account_hour": {"gt": -1}}})
@sharded(lambda: drill_requests().flatmap(after_the_marks))
def test_the_rows_behind_a_cell_of_facts_with_a_watermark_add_up_to_the_reference(dirty, dirty_backend, data, req):
    marked = marked_data(dirty)
    marked.bound()
    rows_behind(dirty, dirty_backend, marked, req, MARKED_MODEL)


def rows_behind(dirty, dirty_backend, data, req, model):
    """The rows behind a cell (`engine.rows`), aggregated as the measure aggregates them, give the reference's value of
    that cell, on its first rows (the totals row among them when it is short)."""
    m = req["measures"][0]
    x = model.measures[m.split("@")[0]]
    try:
        want = Evaluator(data.m, dirty, data).answer(req)
    except Refused:
        return
    b, tables = dirty_backend
    try:
        columns = Engine(model, tables=tables, dialect=b.name).compile(req).columns
    except (QueryError, ModelError):
        return
    for row in [*want[:2], *want[-1:]]:
        cell = dict(zip(columns, row))
        try:
            c = compile_rows(model, req, cell, m, (), 10_000, tables, b.name)
        except QueryError as e:                     # a fact with no link to a dimension the request reads: an empty measure
            assert "has no rows behind the cell" in str(e) and cell[m] in (None, 0), e
            continue
        capped = any(model.modifiers[t].kind == "cap" for t in m.split("@")[1:] if t in model.modifiers)
        agg = "sum" if capped and x.agg == "count" else str(x.agg)       # a capped row counts its share of the threshold
        got = _aggregate(agg, [r[-1] for r in b.query(c.sql)])
        assert same(got, cell[m]) or (got in (None, 0) and cell[m] in (None, 0)), f"cell {cell}: the rows give {got}\n{c.sql}"
