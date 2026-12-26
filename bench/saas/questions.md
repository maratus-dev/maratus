# B2B SaaS: twenty questions and their answers

Data: the synthetic SQLShed "SaaS Subscriptions" set (organisations, users, plans, subscriptions, invoices, usage events).
Answers: `hand/qNN.sql`, run with `hand.py DATA_DIR [qNN ...]`. Second ways: `hand/qNN_b.py` (plain Python loops; q05, q06,
q08, q12, q16-q20), all equal to the SQL.

## Choices common to all questions

- **"Today" is 2025-12-31**, the last day of the events. Weeks and "last 30 days" end with it (30 days = 2025-12-02 .. 12-31).
- **A subscription is live on day D** when `started_on <= D` and (`ended_on` is empty or `ended_on > D`): `ended_on` is the
  first day without service. 181 subscriptions start after today (up to 2026-03-30) and are not counted. 23 end before they
  start (all "ended 2025-12-30, starting later"): they never ran and are not cancellations.
- **MRR of a subscription** = `monthly_price + seat_price * seats`, also for annual plans (their price is already per month;
  an annual invoice is 12 times it). **Paying** = MRR > 0; the Free plan is not paying.
- **One charge per subscription and billing period.** Every (subscription, period_start) has 2 or 3 invoice rows with the same
  amount (46,000 rows, 20,959 periods). We read them as attempts or export duplicates of one charge. Its outcome: paid if any
  row is paid, else refunded, else open, else failed. A "paid, refunded" pair counts as paid. The amount of one charge matches
  the price list, which is why this reading was chosen. If the rows were real separate charges, customers were billed 2-3 times.
- **`deactivated_on = 2025-12-31`** (2,094 of 3,563 deactivations; the days before have 1-7) is an export artefact: such users
  count as still members today. `ended_on = 2025-12-30` has a smaller bump of the same kind (33 real-looking endings against
  about 3 a day); those are kept as written.
- **Usage events are kept as recorded.** No time zone is given (UTC assumed). 75% of events that carry a user are dated before
  that user's `joined_on` or after `deactivated_on`, and about half of all events precede the organisation's signup. Filtering
  them would remove most of the telemetry, so only questions anchored at signup exclude them (by their window).
- Events without a user (14%: jobs, API keys) count for organisation activity and never for user counts.
- Empty `acquisition_channel` (17.6%) is its own group, "unknown". Users joined after today (12) are excluded.

## Sources of definitions

Looked up by web search (the summaries of these pages, 2026-12):
[CM] ChartMogul, MRR movements: https://help.chartmogul.com/hc/en-us/articles/4416682609426
[CMr] ChartMogul, gross vs net retention: https://chartmogul.com/blog/gross-vs-net-retention/
[ST] Stripe Billing analytics (MRR, churn): https://docs.stripe.com/billing/subscriptions/analytics
[NRR] Stripe, net revenue retention: https://stripe.com/resources/more/net-revenue-retention
[MX] Mixpanel, MAU and DAU/MAU stickiness: https://mixpanel.com/blog/mau/
[AM] Amplitude, measuring active users and retention: https://www.amplitude.com/blog/measuring-active-users
"Memory" below means common practice named from memory, **not looked up**.

---

## Every day

### q01. What is our MRR and ARR right now, by plan tier and billing interval?
- Who: founder, CFO; the headline number, plans hiring and spend. Definition: MRR = monthly-normalised value of live paid
  subscriptions; ARR = 12 x MRR [ST], [CM]. Past-due subscriptions stay in MRR [ST].
- Choices: list price times seats, not invoices; live on 12-31; Free excluded.
- **Plausible wrong:** dividing annual plans by 12 again gives 619,003 instead of 791,079 (-22%). "`ended_on` is empty" as
  "live" includes future starts: 861,229 (+9%). Summing December's paid invoice rows gives 1,725,783 (2.2x).
- First rows: business annual 236 orgs, 116,935 MRR; business monthly 231, 133,863; ... all: 1,621 orgs, 791,079 MRR, 9,492,948 ARR.

### q02. How many people and organisations used the product each day in the last two weeks?
- Who: product manager, support lead; spot outages and release effects. Definition: DAU = distinct users with an event that day [AM].
- Choices: any event type counts; jobs without a user count for organisations only.
- **Plausible wrong:** counting events as activity gives 158 a day instead of 136 users (+16%); keeping only events inside the
  user's membership dates gives 124 (-9%).
- First rows: 12-18: 175 users, 155 orgs, 200 events (23 without user); 12-20 (Saturday): 65, 64, 73.

### q03. Which charges of the last 30 days are still not paid, and are those customers still live?
- Who: finance operations; dunning calls today. Definition: unpaid = a charge with no successful or refunded attempt, status
  failed or open (memory).
- Choices: one row per period; Free (amount 0) left out; period starts in 12-02 .. 12-31.
- **Plausible wrong:** counting invoice rows with status failed/open gives 207 rows, 182,111, instead of 9 charges, 6,204 (29x):
  most failed rows were paid on another attempt.
- Rows: failed/ended 1 charge 159; failed/live 3, 3,591; open/live 5, 2,454.

### q04. How many new organisations and users came in this week and this month, by channel?
- Who: growth marketer; moves budget between channels. Definition: signup = `organizations.signed_up_on`; new user =
  `users.joined_on`; a user's channel is the organisation's (memory).
- Choices: week = 12-25 .. 12-31; month = December; "ever paid" = has a paid subscription started by today.
- **Plausible wrong:** counting December subscription starts as signups gives 142 instead of 95 organisations (+49%).
  Dropping the empty channel loses 14 of 95.
- First rows: organic 5 orgs in the week, 24 in December (8 ever paid), 203 / 672 users; outbound 4, 15 (3), 280 / 863.

### q05. Which paying customers have more active users than the seats they bought?
- Who: account manager; upsell calls and contract compliance. Definition: active (provisioned) user = joined and not
  deactivated; over-limit = users > seats of the live subscription (memory).
- Choices: deactivations dated 12-31 count as not yet; Free left out; 20 worst shown with the totals.
- **Plausible wrong:** taking `deactivated_on` literally finds 289 organisations and 6,820 extra users instead of 314 and
  7,637 (-8%, -11%); counting every user ever gives 331 and 8,222.
- First rows: org 1, team, 2 seats, 1,828 users; org 3, business, 7 seats, 669 users. (Far beyond anything a real product
  allows: the generator gives low organisation numbers very many users.)

## Ordinary week

### q06. How did MRR move in each month of 2025: new, reactivation, expansion, contraction, churn?
- Who: CFO, board pack. Definition: MRR movements [CM], between month-end snapshots per organisation.
- Choices: new = first month end ever paying (history from 2023); reactivation = paying again after a month end without;
  a cancel and restart inside one month is expansion or contraction.
- **Plausible wrong:** by subscription instead of by organisation, December shows 57,766 of "new" MRR (all starts) instead of
  28,397 new + 12,903 reactivation, and 83,226 churn instead of 69,142 (+20%).
- First rows: 2025-01 start 422,342, new 64,064, reactivation 18,343, churn 27,486, end 477,263; 2025-12 end 791,079 (= q01).
- Expansion is zero until September: the data has no in-place plan change, only end + new subscription.

### q07. What share of paying organisations did we lose each month?
- Who: head of customer success. Definition: logo churn = organisations paying at the start of the month and not at its end /
  paying at the start [ST], [CM].
- Choices: month-end snapshots; a move to Free is churn; new ones of the month are not in the base.
- **Plausible wrong:** ended subscriptions / live subscriptions gives 11.4% for December instead of 9.47%; dividing by all
  organisations that ever paid gives 6.2%.
- First rows: 2025-01 875 at start, 54 churned, 6.17%; 2025-12 1,689, 160, 9.47%.

### q08. Net and gross revenue retention over the last twelve months, by the tier they had a year ago?
- Who: CFO, investors. Definition: NRR = MRR today of the organisations paying a year ago / their MRR then; GRR the same with
  each organisation capped at its starting MRR [NRR], [CMr].
- Choices: cohort = paying on 2024-12-31; tier as of then; churned count 0; a returned customer counts.
- **Plausible wrong:** all of today's MRR over last year's gives 187% instead of 72.2%; averaging only survivors gives 103%.
- Rows: business 66.2% / 63.9%; enterprise 69.2 / 69.2; starter 143.9 / 74.2; team 70.6 / 64.2; all 72.24% / 67.16%.

### q09. Why did customers cancel in the fourth quarter, and how much MRR went with each reason?
- Who: product and sales leads; roadmap and pricing. Definition: cancellation = a paid subscription that ran and ended in the
  quarter; reason as recorded (memory).
- Choices: by subscription (each has its reason); "since returned" = a later paid subscription live today.
- **Plausible wrong:** every row with an end date in the quarter gives 617 cancellations instead of 507 (90 are Free, 23
  never started); MRR 238,230 instead of 229,002.
- Rows: price 138 / 61,985 (16 returned); missing_features 128 / 56,736; no_longer_needed 103 / 49,060.

### q10. MAU, average DAU and stickiness by month of 2025?
- Who: product manager; is the product a habit. Definition: stickiness = average DAU over all days of the month / MAU [MX], [AM].
- Choices: all calendar days, weekends included; users of events.
- **Plausible wrong:** averaging working days only raises December stickiness from 3.53% to 4.23% (+20%); adding daily users to
  get MAU gives 4,410 instead of 4,025; the membership filter gives MAU 3,517 (-13%).
- First rows: 2025-01 MAU 4,679, DAU 169.0, 3.61%, 1,903 orgs; 2025-12 4,025, 142.3, 3.53%, 1,712.

### q11. How many paying customers did nothing for 30 days, and how much MRR is that?
- Who: customer success; who to call before renewal. Definition: inactive account = no event of any kind in 30 days (memory).
- Choices: jobs and API calls count as use; the last column also counts accounts with no person's event.
- **Plausible wrong:** over all organisations, churned and Free included, 1,326 are silent instead of 717 (+85%). Ignoring
  jobs without a user gives 812 (+13%).
- Rows: business 206 of 467 (44.1%), 107,324 MRR; enterprise 123 of 263; all 717 of 1,621 (44.2%), 353,132 of 791,079.

### q12. Billed, collected, refunded and still unpaid by month of 2025; was anyone charged twice?
- Who: finance controller; month close and cash forecast. Definition: collection rate = paid / billed, by the month the
  charge was issued (memory).
- Choices: one charge per period; an annual charge stands wholly in its month (cash view, not revenue recognition);
  payments of late December arrive in January and are in the data.
- **Plausible wrong:** summing invoice rows bills 22,110,525 in 2025 instead of 10,064,007 (2.2x), "collects" 19,433,548
  instead of 9,925,859 and shows a rate of 87.9% instead of 98.6%.
- Finding for finance: 9,180 of 11,332 charges have more than one row marked paid (9,507,689 more than once).
- First rows: 2025-01 665 charges, billed 576,744, collected 572,429, rate 99.25%, 540 paid more than once.

### q13. Which acquisition channel brings paying customers and the most MRR per account?
- Who: marketing lead; budget for next quarter. Definition: ARPA = MRR / paying accounts [CM]; conversion = ever had a paid
  subscription / signed up (memory).
- Choices: "unknown" is kept; organisations signed up by today.
- **Plausible wrong:** dropping the empty channel loses 16.7% of MRR; dividing by all accounts gives ARPA 264 instead of 488.
- First rows: organic 759 orgs, 89.3% ever paid, 413 paying, 208,783 MRR, ARPA 505.53; partner ARPA 590.17 (highest).

### q14. What share of paying organisations used each feature in the last 28 days, by tier?
- Who: product manager; what to keep, gate or promote. Definition: adoption = accounts that used the feature / all accounts that
  could (memory).
- Choices: 28 days = 12-04 .. 12-31; the base is every live paying organisation, also the silent ones.
- **Plausible wrong:** over active organisations only, report_run is 44.1% instead of 23.5% (1.9x); share of events instead of
  share of organisations gives 26-31%.
- First rows: business alert_fired 35 of 467 (7.5%); api_call 70 (15.0%); dashboard_view 99 (21.2%).

### q15. How much of the seats customers pay for is really taken, by tier?
- Who: customer success and pricing; downgrade risk. Definition: seat utilisation = active users, capped at the seats, /
  seats bought (memory).
- Choices: cap per organisation; organisations without users stay in the denominator; Free left out.
- **Plausible wrong:** the uncapped ratio is 63.8% instead of 28.4% (2.2x): a few accounts far over limit hide the empty seats.
- Rows: business 30.1%; enterprise 26.7; starter 27.6; team 28.4; all 28.37% (13,761 users on 21,583 seats).

## Hard, and asked

### q16. Revenue and logo retention of each quarterly cohort of new paying customers after 3, 6 and 12 months?
- Who: CFO and investors; is each new cohort better than the last. Definition: cohort by first paid month; net revenue
  retention of the cohort = its MRR k months later / its first MRR [CMr], [NRR].
- Choices: first paid = first month end with MRR (a subscription living only inside a month is not seen); k counted from each
  organisation's own month; a cell appears only when the whole quarter is old enough.
- **Plausible wrong:** averaging only those still paying turns 2024-Q4 at 12 months from 63.9% into 103.6%.
- First rows: 2023-Q1 (15 orgs) 98.9%, 90.4%, 65.8%; 2024-Q4 (308) 71.8, 61.9, 63.9. A cohort can rise again between 6 and
  12 months (2024-Q2: 51.6% to 72.2%) because of reactivations.

### q17. Of the users and of the organisations that joined in a month, how many are active one, two and three months later?
- Who: product lead; onboarding of people against onboarding of companies. Definition: N-month retention = share of the
  cohort active in the N-th calendar month after joining [AM].
- Choices: two entities with their own start dates; the organisation is active if anything of it happened; cohorts
  January-September 2025; the denominator is everyone who joined, active or not.
- **Plausible wrong:** "came back at any time after joining" gives 62.6% for users instead of about 15% (4x). Answering for users
  with the organisations' curve gives about 55% (3.7x).
- First rows: organisation 2025-01: 89, 47.2%, 60.7%, 51.7%; user 2025-01: 874, 14.4%, 15.6%, 13.7%.

### q18. Do organisations that activate in their first two weeks pay more often at day 90?
- Who: growth product manager; whether to invest in onboarding. Definition: activated = within 14 days of signup, at least two
  different users seen and at least one report run (our rule; the idea of an activation event, memory and [AM]).
- Choices: signups January-September 2025 so that day 90 has passed; paying = a paid subscription live on day 90.
- **Plausible wrong:** "ever paid" gives 93.2% against 93.4% / 88.6%; activation counted over the whole life instead of 14 days
  calls 562 organisations activated instead of 44 (13x).
- Rows: activated 44, 20 paying, 45.5%; not activated 707, 357, 50.5%. No sign that activation helps here.

### q19. Did usage fall before customers cancelled, compared with customers who stayed?
- Who: customer success analytics; whether to build a churn warning on usage. Definition: events in the 30 days before the
  end against the 30 days before that; "halved" = last <= half of earlier (memory).
- Choices: paid subscriptions that lasted 60+ days; cancellations 2025-01-01 .. 12-29 (not the 12-30 bump); the control is
  live subscriptions, their "end" set to 2026-01-01; events of the organisation.
- **Plausible wrong:** looking at the cancelled alone, "51.6% of them halved their usage" reads as a warning sign; the
  customers who stayed halve just as often (51.0%). The finding is the comparison: none.
- Rows: cancelled 784, 1.614 to 1.579 events (0.98), 45.7% silent; live 1,435, 1.556 to 1.702 (1.09), 44.3%.

### q20. How much of failed payments do we recover, how fast, and do non-payment cancellations show unpaid bills?
- Who: finance operations and CFO; dunning policy, involuntary churn. Definition: recovery rate = charges with a failed attempt
  that were paid in the end / charges with a failed attempt (memory).
- Choices: charges of 2025; a refunded one counts as recovered; days from period start to first payment; unpaid = failed or
  open in the 60 days before the end.
- **Plausible wrong:** counting failed invoice rows as lost money gives 1,610,852 instead of 97,603 unrecovered (16.5x).
- Rows: business 94.8% recovered, 10 days; all 1,656 failed charges, 1,584 recovered (95.65%), 9 days, 97,603 unrecovered;
  132 non-payment cancellations, only 2 with an unpaid charge (the reason and the invoices do not agree in this data).

---

## Is it possible? (read as a sceptic)

Totals agree across questions: MRR 791,079 in q01, q06, q11 and by channel in q13; 1,621 paying organisations in q01, q07,
q11, q15; 875 and 422,342 at the start of 2025 in q07 and q08; 314 over-limit organisations in q05 and q15. Shares are within
0..1 (starter NRR above 100% is possible). What a real company would not show: thousands of users on a two-seat plan, most
paid charges repeated, 44% of paying accounts silent for a month, DAU/MAU of 3.5%, events before signup. These come from the
synthetic data and are reported, not repaired.
