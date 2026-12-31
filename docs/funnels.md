# Funnels

Steps in order within a time limit. [Back to the README](../README.md).

"Viewed, then carted, then bought, within a day" per customer, or per session: a funnel's steps are measures.

```yaml
facts:
  events: {table: events, date: event_time, entity: customer_id}      # `time:` when the date column has no time
funnels:
  purchase:
    fact: events
    within: 1 day                       # from the first step to the last; required
    steps: {viewed: "event_type = 'view'", carted: "event_type = 'cart'", bought: "event_type = 'purchase'"}
measures:
  purchase_conversion: {expr: "purchase.bought / nullif(purchase.viewed, 0)"}
```

```python
engine.show({"measures": ["purchase.viewed", "purchase.carted", "purchase.bought", "purchase_conversion"], "by": ["month", "channel"]})
```

- A customer reaches a step when its rows go through the steps in order (other events in between are fine) within
  `within` of the first step, as ClickHouse's `windowFunnel` and the ordered funnels of Amplitude and Mixpanel.
- Each customer is counted once, in the row of the start that got furthest (the earliest of those): the month of that
  view and the channel of that view's campaign. Filters cut every step (`country: DE`: German customers' events only).
- `period` picks the starts; the next steps may come after it. A start whose window is not over by `as_of` is not
  counted yet, so the last day does not look like a drop in conversion.
- `per: session` counts sessions instead of customers. A step takes filters, `@total`, `@by`, `@ignore` and `@share(dimension)`;
  `@ignore(period)` counts every start up to `as_of`.
- On a fact of intervals the steps are its rows when they start: a pro subscription, then a basic one within 60 days.
- `hold: product` keeps one product through the steps (Mixpanel's "hold property constant", MetricFlow's
  `constant_properties`): a customer who viewed one product and bought another has not bought in this funnel.
- `exclude` names rows the journey must not pass through between two steps (Mixpanel's and Amplitude's exclusion
  steps): bought straight from the cart, with no other view between the cart and the purchase. A customer who looked
  again stops at the cart, from that start.
- `order: strict` allows no other event between a step and the next (Amplitude's "exact order"); `order: any` takes
  the steps after the first in any order within `within` (a purchase before the cart counts).
- `times` are measures of the time to convert, between two steps of the customers who got to the later one: the
  median, the average, a quantile, in minutes, hours or days (Mixpanel's and Amplitude's time to convert).

```yaml
  checkout:
    fact: events
    within: 1 day
    steps: {viewed: "event_type = 'view'", carted: "event_type = 'cart'", bought: "event_type = 'purchase'"}
    exclude: {looked_again: {where: "event_type = 'view'", between: [carted, bought]}}
    times: {hours_to_buy: {agg: median, unit: hours}, minutes_to_cart: {agg: avg, to: carted, unit: minutes}}
```

On ClickHouse a funnel whose answer has no key from the start row (no breakdown, or the customer's country) is
counted by its own `windowFunnel`: on REES46 the users' funnel of a month takes 2.6 s instead of 18.7 s with the
window functions every database runs.
