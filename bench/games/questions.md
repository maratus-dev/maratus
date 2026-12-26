# Games analytics: twenty hand-answered questions

Field: the PowerWash Simulator research-edition event data (player ids, levels, progress, an
in-game credit currency, sessions, study prompts about mood and motivation, and cosmetic rewards).
The answers are hand-written DuckDB queries in `hand/q01.sql` ... `hand/q20.sql`, run by
`hand.py DATA_DIR [qNN ...]`; alternate counts for the five hard questions and for three ordinary
questions are in `hand/qNN_b.sql` or `hand/qNN_b.py`.

## Sources and definitions

- **Data descriptor**: "An intensive longitudinal dataset of in-game player behaviour and
  well-being in PowerWash Simulator", Scientific Data 10, 622 (2023),
  https://doi.org/10.1038/s41597-023-02530-3 (open-access full text read through
  https://pmc.ncbi.nlm.nih.gov/articles/PMC10499864/). The paper defines the six in-game survey
  items, the 1-1000 visual analogue scale (VAS), the prompting rules (at most six prompts per hour
  of active play, at least five minutes apart, a 10% Wellbeing prompt at login), the voluntary
  in-menu mood item (at most once per 30 minutes), and the reward rule (one cosmetic unlocked per
  12 questions answered, five items in total).
- **Dataset codebook**: `codebook.xlsx` supplied with the data. It defines the events (for example
  `job_started` = first start of a job, `job_resumed` = re-entry to an already begun job,
  `job_completed` = job cleaned in its entirety, `game_saved` = periodic save/state, 
  `update_current_state` = state every 10 s in a level), the variables (CurrentSessionLength =
  total whole minutes since the game was launched in the current play session;
  CumulativeTimeSpentInLevel = seconds spent in the current level; CampaignProgressionAmount =
  proportion 0-1 of campaign levels completed; LevelProgressionAmount = proportion 0-1 of the
  current level's dirt cleaned), and the level/washer/nozzle/extension names.
- **DAU / WAU**: "active users" in the standard product-analytics sense, distinct users with an
  activity event in a calendar day / week. Definition checked at
  https://en.wikipedia.org/wiki/Active_users (looked up; the article notes there is no single
  industry standard, so the event that counts as "active" is stated per question).
- **Cohort retention D7 / D30**: the mobile-game analytics convention in which a player is assigned
  to the cohort of their first-activity day and is retained at Dn if they are active again on one
  of days 1..n after that first day. Source: GameAnalytics / Adjust glossary standard definition,
  from memory; the Adjust pages returned HTTP 429 during this task, so **not looked up**.
- **Session**: the dataset's own definition is the in-game `CurrentSessionLength` counter
  (whole minutes from game launch to `exited_game`), not a derived inactivity gap. The paper says
  the game was closed by the player or otherwise; the counter continues counting while the game is
  left open, so a validity window is applied in q16.
- **Virtual currency / balance**: Credits are an in-game currency earned in normal play and spent
  on washers, extensions, nozzles, soaps and cosmetics (dataset codebook; data descriptor methods).
  A player's balance is a stock, purchases are sinks, and no source of a credit price exists in the
  data. Economy design terminology ("faucets and sinks", concentration of money supply) follows
  the textbook *Virtual Economies: Design and Analysis* (MIT Press, 2014), cited from memory,
  **not looked up**.
- **Funnel / completion rate**: a job started by a player is retained to completion if that same
  player has a `job_completed` for the job; the codebook's definition of a job as a full level and
  of its task/subtask parts is used. Standard game-analytics funnel terminology, from memory,
  **not looked up**.

## Data inventory, dirt and common choices

The parquet directory has 15 event tables plus `demographics` (11,080 rows, one per player).
Coverage is 2022-08-18 13:06 UTC through 2023-03-31 06:23 UTC for logins/exits, but job and study
tables stop at 2023-03-29 00:45 UTC, `game_saved` stops at 2023-02-03 14:59 UTC, and
`update_current_state`, `study_reward_unlocked` and `study_reward_claimed` start on 2023-01-31
(the telemetry-version switch). There is no declared primary key, no session id, no A/B group,
and no price for purchased items.

Dirt found and how it is handled:

| Dirt | Size in these data | Handling |
|---|---|---|
| `Time` (player local) versus `Time_utc` | offsets from -10 to +13 hours, mostly whole hours; 6 players change offset across DST | cross-player days and weeks use **UTC**; only q12 uses player-local `Time` |
| `CurrentGameMode = 'None'` string (not NULL) | `exited_game` 7,674 rows; `job_exited` 256; also in study/mood events | treated as missing ("no level"), never as a mode called None |
| `CurrentJobName` / mode NULL | `exited_game` 14 NULL mode; job_exited 256 'None' | excluded where a mode/job is required; counted as "No level" in q13 |
| `study_prompt_answered.response` NULL | 28,669 of 702,209 events (4.08%), all prompt types | excluded from score means/shares (q02, q13, q14), counted as missing in q05; still counted as answered events in q20 |
| negative `CurrentSessionLength` | game_saved 10, update_current_state 1,659, exited_game 5, job_exited 10, job_started up to -26 | impossible clock noise; excluded from session calculations (q16) |
| `CurrentSessionLength > 1440` min | 6 exits, up to 7,310 min (5.1 days) | excluded from "play session" q16 as game left open; total effect is only +346 h out of 153,383 h |
| duplicate/burst `job_completed` rows | 927 extra rows over 27 (pid, time, job) keys; one player has 566 rows for 47 keys | for completion counts (q06), dedupe by (pid, Time_utc, LastJobCompleted); q08/q19 use distinct players or deduped completions; raw-rate wrong answer quantified in q08 |
| `item_purchased` repeated timestamps | 156,196 repeated (pid, Time_utc) keys beyond first, 822 exact duplicate rows, 92 items | rapid same-second purchases are real repeated buys (e.g. 54 liquid rows in one second with changing balance), so each row is kept as one item purchase; q03/q10 quantify the "one checkout" wrong answer |
| reward claim/unlock counts disagree | 17,126 claims vs 9,623 unlocks; 17,126 distinct claim (pid,reward) pairs vs 8,895 unlock pairs; 8,433 claimed pairs have no unlock record | report both event counts and distinct players; do not treat claims as a subset of unlocks |
| balances extreme | exit balances median 675, mean 1.87 million, max 9,999,988,000 at latest exit (34.2 billion at any event) | never average balances as "typical"; q18 reports median, mean, total and top-1% share separately |
| incomplete tail/start | 2023-03-29 to 03-31 are partial (logins/exits only), 2022-08-18 starts at 13:06 UTC | daily questions use 14 full UTC days 2023-03-15..2023-03-28; weekly use 8 full weeks 2023-01-30..2023-03-26; cohorts limited to first days 2022-08-22..2023-02-26 so all have 30-day follow-up |
| demographics | age NULL 116, age 99-118 suspicious; country NULL 410; 60 raw gender strings; `responses` NULL 1,038 and not equal to event counts | no question uses age/gender; first_login is UTC and equals min `player_logged_in.Time_utc`; new players in q01 come from `first_login` |
| campaign progression span | 10,497 of 11,080 players have any non-null CampaignProgressionAmount; 583 have none | q09 denominator is players with at least one recorded campaign progression; source is max over six event tables to cover the telemetry switch |

All queries use `read_parquet('{data}/<table>.parquet')`; `hand.py` replaces `{data}` with DATA_DIR
and runs one query at a time with `threads=2`, `memory_limit='2GB'` and the working folder's
`.slot/tmp` as DuckDB temp directory. All answers have an explicit ORDER BY.

## Everyday questions (q01-q05)

### q01. Last 14 days: how many players played each day, how many sessions, and how many were new?

- **Who asks and why.** Live-ops / community manager in the daily stand-up: is the game healthy,
  are new players still arriving, and is the daily player count tracking sessions?
- **Definition and source.** DAU = distinct `pid` with a `player_logged_in` event on that UTC date;
  sessions = count of `player_logged_in` events (one per launch/relogin); new players = `pid` whose
  `first_login` UTC date equals that date. DAU definition looked up (Wikipedia "Active users");
  first_login is the dataset codebook's person-level first-login timestamp.
- **Choices about dirt, edges, time zones, incomplete periods.** UTC day from `Time_utc`, not
  local `Time`. Chronological window is the last 14 complete UTC days 2023-03-15..2023-03-28;
  2023-03-29..31 are partial (the data stop during 03-29..31) and 2022-08-18 is a partial launch
  day. `demographics` has unique pids; `first_login` is UTC. No missing codes in this table.
- **Plausible wrong answer and how far off.** Counting `player_logged_in` rows as DAU (sessions as
  users) gives 2,675 active user-days vs the correct 1,850 over the 14 days, **+44.6%** (for
  example 218 vs 160 on 2023-03-15, +36%).
- **First rows of the answer.**

```
day        | dau | sessions | new_players
2023-03-15 | 160 | 218      | 13
2023-03-16 | 129 | 182      | 11
2023-03-17 | 127 | 188      | 11
2023-03-18 | 145 | 199      | 16
2023-03-19 | 144 | 216      | 27
```

### q02. Last 14 days: what is the daily mood pulse from the in-game Wellbeing prompt?

- **Who asks and why.** Product/UX lead and community manager daily: are players feeling good in
  play today, how many answered, and is the low-mood tail growing?
- **Definition and source.** Daily answer count, distinct answering players, mean and share below
  500 of the in-game Wellbeing VAS ("How are you feeling right now?", 1-1000, endpoints Very
  bad/Very good), from `study_prompt_answered` where LastStudyPromptType = 'Wellbeing'. Prompt,
  scale and wording from the data descriptor methods; event/variable semantics from the codebook.
- **Choices about dirt, edges, time zones, incomplete periods.** UTC day, same 14 complete days as
  q01. `response IS NULL` (28,669 events overall; 552 in these 14 days across all prompt types) is
  excluded from mean and denominator. Voluntary in-menu `mood_reported` answers are **not** mixed
  in (different cadence and selection; compared in q17). `CurrentGameMode='None'` is left as is
  here; q13 splits it out. `share_below_500` is a count ratio over non-null answers, not a mean of
  a flag over missing rows.
- **Plausible wrong answer and how far off.** Averaging all six study prompt types (Enjoyment,
  Focus, Competence, etc. are on different constructs and report higher) gives mean 805.56 and
  low-share 8.35% vs the correct Wellbeing mean 759.26 and low-share 12.72% for this period:
  mean **+46.3 points**, low-mood share understated by **4.37 percentage points (34% relative)**.
- **First rows of the answer.**

```
day        | answers | players | mean_score | share_below_500
2023-03-15 | 240     | 111     | 768.19     | 0.1208
2023-03-16 | 187     | 91      | 716.74     | 0.1872
2023-03-17 | 219     | 91      | 756.08     | 0.137
2023-03-18 | 265     | 100     | 759.82     | 0.1245
```

### q03. Last 14 days: how many purchases and buyers per day, and which item leads that day?

- **Who asks and why.** Economy/community manager daily: are players buying consumables and
  upgrades, how many distinct buyers, and which cleaning liquid or tool is moving?
- **Definition and source.** A purchase = one `item_purchased` row (`LastItemPurchased` names the
  item). Buyers = distinct `pid`. Top item = most purchase rows that day, ties broken
  alphabetically. Item names and meaning of the event from the codebook. There is **no price** in
  the data, so this counts units/events, not credits or revenue.
- **Choices about dirt, edges, time zones, incomplete periods.** UTC day, 14 complete days ending
  2023-03-28. Each row is kept as one purchase even when several rows share a timestamp: the data
  show genuine rapid repeated buys (for example 54 liquid purchases in one second with different
  balances), plus 822 fully duplicated rows globally (0.27%); the chosen unit is the event row.
  Ties for the top item are ordered by item name to make the winner deterministic. Missing
  `LastItemPurchased` does not occur.
- **Plausible wrong answer and how far off.** Collapsing each (pid, Time_utc) pair into one
  "checkout/transaction" gives 3,536 transactions instead of 6,224 purchase events for the 14 days,
  **-43.2%**, because consumable buying comes in same-second bursts; it also distorts the item mix
  (q10 shows the effect).
- **First rows of the answer.**

```
day        | purchases | buyers | top_item                    | top_item_purchases
2023-03-15 | 533       | 57     | CLEANINGLIQUID_METAL_NAME   | 90
2023-03-16 | 561       | 45     | CLEANINGLIQUID_UNIVERSAL_NAME | 130
2023-03-17 | 342       | 53     | CLEANINGLIQUID_UNIVERSAL_NAME | 42
2023-03-18 | 369       | 51     | CLEANINGLIQUID_STONE_NAME   | 78
```

### q04. Last 14 days: which ten jobs were started most often, and by how many players?

- **Who asks and why.** Content/live-ops planner weekly-to-daily: which levels are players
  choosing right now, to schedule posts, guides or challenges around them?
- **Definition and source.** `job_started` events only (first start of a job, as defined in the
  codebook), by `CurrentJobName`, all game modes; distinct starters; share of all starts in the
  window. Re-entries (`job_resumed`) are a different event in the codebook and are not counted as
  starts.
- **Choices about dirt, edges, time zones, incomplete periods.** UTC window 14 complete days
  2023-03-15..03-28. No dedupe of `job_started` (1 repeated (pid,Time_utc) key globally per the
  data source note, negligible); 60 job names exist (41 campaign plus time/water/challenge
  variants). Ties ordered by job name; LIMIT 10 with fixed ORDER BY.
- **Plausible wrong answer and how far off.** Counting `job_resumed` together with `job_started`
  as "job entries" makes RECREATIONGROUND_PLAYGROUND #1 with 403 entries vs its true 163 starts
  (**+147%**) and pushes HOME_VAN (242 starts, 256 entries) from #1 to #6; using raw
  `job_completed` events instead of starts also ranks NATIONALPARK_SHOEHOUSE #2 (185 completions)
  where starts rank it #4 (175), because completions of old attempts burst and do not equal starts
  in the same window.
- **First rows of the answer.**

```
job                         | starts | players | share_of_starts
HOME_VAN                    | 242    | 219     | 0.0599
RESIDENTIALSMALL_BACKYARD   | 200    | 189     | 0.0495
SUBURBIA_VINTAGECAR         | 180    | 178     | 0.0445
NATIONALPARK_SHOEHOUSE      | 175    | 175     | 0.0433
HOME_GOLFCART               | 172    | 168     | 0.0425
```

### q05. Last 14 days: how many study prompts were answered and what share has no recorded response?

- **Who asks and why.** Study operations/data manager daily: did the survey pipeline deliver
  answers, and is the missing-response share within the usual range?
- **Definition and source.** Event count, non-null response count, missing count/share and
  distinct players with at least one non-null response on each day from
  `study_prompt_answered`. Response items and 1-1000 VAS from the data descriptor; the event
  semantics from the codebook.
- **Choices about dirt, edges, time zones, incomplete periods.** UTC day, 14 complete days. The
  missing value is a **NULL in `response`**, not an empty string or zero; a 0 would be a valid VAS
  point, so NULL is the only missing code. `count(*) - count(response)` is the missing numerator;
  players_answering counts only players with a non-null answer that day. Events with missing
  responses are retained in `events` and in the denominator (they are still delivered events).
- **Plausible wrong answer and how far off.** Treating every `study_prompt_answered` row as a
  completed answer (or reporting `count(response)` as the event total) gives a missing share of
  0.00% vs the true **3.18%** (552 missing of 17,345 events in the 14 days) and reports 16,793
  answers instead of 17,345 delivered events (-3.18%).
- **First rows of the answer.**

```
day        | events | answered | missing_response | missing_share | players_answering
2023-03-15 | 1315   | 1247     | 68               | 0.0517        | 152
2023-03-16 | 1043   | 956      | 87               | 0.0834        | 122
2023-03-17 | 1081   | 1047     | 34               | 0.0315        | 115
2023-03-18 | 1318   | 1230     | 88               | 0.0668        | 126
```

## Ordinary weekly questions (q06-q15)

### q06. Last 8 full weeks: what was the weekly engagement scorecard?

- **Who asks and why.** Studio leadership / product manager in the weekly business review: weekly
  active players, sessions, jobs started, jobs completed and purchases, week over week.
- **Definition and source.** WAU = distinct `pid` with a `player_logged_in` event in the Monday-
  Sunday UTC week; sessions = login events; job_starts = `job_started` events; job_completions =
  deduped `job_completed` events; purchases = `item_purchased` rows. Active-user definition looked
  up (Wikipedia "Active users"); event meanings from the codebook.
- **Choices about dirt, edges, time zones, incomplete periods.** Eight full ISO weeks starting
  Monday 2023-01-30 through Monday 2023-03-20 (cutoff 2023-03-27 UTC); week 2023-03-27 is partial
  and excluded. UTC week boundaries. `job_completed` is deduped by
  (pid, Time_utc, LastJobCompleted) to remove burst-repeat rows (927 extra rows globally; the
  effect within these 8 weeks is small because bursts are concentrated in one player's sessions);
  no other table deduped. A player active on several days counts once in WAU, not
  once per day. Week 2023-01-30 straddles the telemetry switch (reward/state events start
  01-31) but login, job and purchase events are available throughout, so the scorecard is
  comparable.
- **Plausible wrong answer and how far off.** Summing daily DAU across the seven days of a week
  instead of counting distinct players in the week overstates WAU by **+66.5%** in the 2023-01-30
  week (5,421 vs 3,255) and **+108.9%** in the 2023-02-06 week (2,989 vs 1,431); across all eight
  weeks the overstatement ranges from +67% to +109% (average about +95%).
- **First rows of the answer.**

```
week_start | wau  | sessions | job_starts | job_completions | purchases
2023-01-30 | 3255 | 8815     | 14675      | 12986           | 26924
2023-02-06 | 1431 | 4574     | 7824       | 7175            | 12789
2023-02-13 | 1119 | 3167     | 5785       | 5154            | 8341
2023-02-20 | 862  | 2542     | 4320       | 3912            | 8341
```

### q07. What share of each weekly signup cohort returns within 7 days and within 30 days?

- **Who asks and why.** Growth/product analyst in the weekly retention review: is the game
  retaining new players after their first day, and did the January 2023 recruitment wave retain
  better or worse than the August launch wave?
- **Definition and source.** First-activity day = UTC date of a player's first `player_logged_in`
  event (equals `demographics.first_login` date). Cohort week = Monday of that date. D7 = share
  with another login on UTC days 1..7 after the first day; D30 = days 1..30. D7/D30 cohort
  retention convention from GameAnalytics/Adjust glossary, from memory, **not looked up**.
- **Choices about dirt, edges, time zones, incomplete periods.** UTC date, not local date; daily
  activity is any `player_logged_in` event that date, and the first day itself does not count as a
  return. Cohorts are restricted to first days 2022-08-22..2023-02-26: this excludes the partial
  launch week (data start 2022-08-18) and any cohort without a full 30-day follow-up before the
  data end (2023-03-31 for logins). Players with no later login are counted in the denominator as
  not retained. Multiple logins in the window count once.
- **Plausible wrong answer and how far off.** Defining "retained" as "ever logged in again before
  the data end" (no window) gives 1,359/1,891 = **71.9%** for the 2022-08-22 cohort vs D7 53.68%
  (**+18.2 percentage points, +34% relative**) and vs D30 63.14% (+8.8 pp).
- **First rows of the answer.**

```
cohort_week | new_players | d7_players | d7_rate | d30_players | d30_rate
2022-08-22  | 1891        | 1015       | 0.5368  | 1194        | 0.6314
2022-08-29  | 721         | 361        | 0.5007  | 432         | 0.5992
2022-09-05  | 428         | 208        | 0.486   | 250         | 0.5841
2022-09-12  | 211         | 92         | 0.436   | 111         | 0.5261
```

### q08. Which Career jobs do players start but not finish? (completion rate by level)

- **Who asks and why.** Level designer / content lead weekly: which Career levels cause the most
  abandonment and should be retuned, shortened or explained?
- **Definition and source.** For each of the 38 Career jobs present in the data: starters =
  distinct players with `job_started` in Career mode for that job; completers = distinct players
  with `job_completed` in Career mode for that job; completion_rate = completers / starters (0-1).
  Job, Career mode and start/completion semantics from codebook and data descriptor. Funnel
  completion-rate definition from game analytics practice, from memory, **not looked up**.
- **Choices about dirt, edges, time zones, incomplete periods.** Whole available period; no time
  truncation because Career progression is a player-level lifecycle metric. Distinct **players**,
  not events, makes the metric immune to `job_completed` bursts and replay counts. Mode `'None'`
  and NULL excluded by requiring CurrentGameMode = 'Career'; FreePlay/Special/Challenge jobs
  excluded. A job started by a player and completed by a different player is not matched at the
  player level here (it is a cohort funnel, not a per-attempt pairing). No job gets >1; ties
  ordered by job.
- **Plausible wrong answer and how far off.** Using raw `job_completed` event counts divided by
  raw `job_started` event counts produces impossible rates above 1: FAIRGROUND_FORTUNETELLERCARAVAN
  1,887/1,622 = **1.1634 (116.3%)** vs the true distinct-player rate 0.9785 (97.85%), a **+18.5
  percentage-point / 19% inflation**; HOME_DRILL 1.0253 vs 0.9859, FIRESTATION_FIREHELICOPTER
  1.0163 vs 0.9542, DESERT_UFO 1.0035 vs 0.9885. The burst rows are only 0.7% of all Career
  completions but concentrate on those levels.
- **First rows of the answer (lowest completion rate first).**

```
job                       | starters | completers | completion_rate
RESIDENTIALSMALL_BACKYARD | 9448     | 8044       | 0.8514
RECREATIONGROUND_PLAYGROUND | 6817   | 5906       | 0.8664
FIRESTATION_FIRESTATION  | 4353     | 3846       | 0.8835
NATIONALPARK_TREEHOUSE    | 2392     | 2177       | 0.9101
RECREATIONGROUND_SKATEPARK | 4926    | 4507       | 0.9149
```

### q09. How far had players progressed through the Career campaign, and how many finished it?

- **Who asks and why.** Product/design lead and finance planning: what share of the player base
  completed the campaign, where is the mass stalled, and how many players are in each progression
  band?
- **Definition and source.** CampaignProgressionAmount = proportion 0-1 of main-campaign levels
  completed (codebook). For each player, take **maximum ever recorded** value across all event
  tables that carry the field (`exited_game`, `job_completed`, `item_purchased`,
  `study_prompt_answered`, `game_saved`, `update_current_state`) to cover the 2023-01-31 telemetry
  switch; bucket into ten-percentage-point bands plus a 100% band. Source: codebook definition of
  the variable; the data descriptor explains campaign progress.
- **Choices about dirt, edges, time zones, incomplete periods.** No time zone needed (proportions,
  not time buckets). Because a player can reset their campaign (codebook notes some fields are not
  cleared), max over all observations is the "ever reached" measure; it is not current progress
  after a reset. Only non-null values count; 10,497 of 11,080 players have at least one; 583
  players with no campaign-bearing event are outside the denominator (documented, not silently
  dropped). `game_saved` and `update_current_state` add 15 players and no extra completers
  relative to the four smaller tables (10,497 vs 10,482 players; completers identical 1,259).
  Boundary uses 0.9999999 for 100% to absorb float representation; 1.0 appears exactly.
- **Plausible wrong answer and how far off.** Using only `exited_game` (the intuitive "look at
  exit balances/progress" table) covers 10,367 players with non-null campaign progress and finds
  1,101 completers = **10.62%** vs the all-source **12.0%** (1,259 of 10,497); it misses 158
  completers (**-12.5% relative**) and understates the completion share by 1.37 percentage points.
  If all 10,834 exit players including NULL campaign rows are used it is 10.16%.
- **First rows of the answer.**

```
bucket | players | share
0-9%   | 3735    | 0.3558
10-19% | 1616    | 0.1539
20-29% | 910     | 0.0867
30-39% | 770     | 0.0734
40-49% | 466     | 0.0444
...
90-99% | 239     | 0.0228
100%   | 1259    | 0.1199
```

### q10. What is the mix of item purchases by category, and how many buyers does each have?

- **Who asks and why.** Economy designer and finance business partner weekly: which sinks absorb
  the most purchases (consumables vs tools vs cosmetics), and how broad is the buyer base per
  category? There is no real money or credit price in the data, so this is a unit mix, not revenue.
- **Definition and source.** Item name prefixes from the codebook item list: CLEANINGLIQUID =
  Cleaning liquids; POWERWASHER = Washers; EXTENSION = Extensions; NOZZLE = Nozzles; the remaining
  prefixes EXTENSIONSKIN, WASHERSKIN, GLOVES, OUTFIT = Cosmetics. Purchases = `item_purchased` rows;
  buyers = distinct `pid` per category; share = category rows / total rows.
- **Choices about dirt, edges, time zones, incomplete periods.** Whole study period (2022-08-18 to
  2023-03-29 UTC); no time edge issue because it is all available data. `split_part(...,'_',1)` is
  exact for all 92 item names; no NULL names. Rows are counted as events (same choice as q03; the
  822 exact duplicate rows are 0.27% and not removed). Buyer counts across categories overlap
  (buyers are distinct within a category, not mutually exclusive), so they do not sum to a total
  unique buyer count.
- **Plausible wrong answer and how far off.** Collapsing same (pid, Time_utc) rows into one
  "checkout" makes cleaning liquids look like 39.05% of purchases instead of **59.28%** (-20.2 pp),
  extensions 22.87% instead of 11.70% (+11.2 pp), and washers 8.52% instead of 4.23%; the ranking
  of categories changes (Extensions becomes #2 above Cosmetics). A different wrong answer calls
  the 59.3% a share of **spending**: no prices exist, so credit revenue share cannot be computed.
- **Answer.**

```
category        | purchases | buyers | share_of_purchases
Cleaning liquids | 181961   | 3201   | 0.5928
Cosmetics       | 52470     | 2703   | 0.1709
Extensions      | 35915     | 6948   | 0.117
Nozzles         | 23646     | 6111   | 0.077
Washers         | 12983     | 6295   | 0.0423
```

### q11. Last 8 full weeks: how many players bought for the first time each week?

- **Who asks and why.** Economy/finance analyst weekly: is the store reaching new players or only
  converting the same early buyers, and how does first-purchase conversion compare with active
  players?
- **Definition and source.** New buyer = player whose first-ever `item_purchased` event (any item,
  including cleaning liquids) falls in the UTC week; WAU denominator = distinct players with a
  `player_logged_in` event that week; new_buyer_rate = new buyers / WAU. Active-user definition
  looked up (Wikipedia "Active users"); purchase event from codebook.
- **Choices about dirt, edges, time zones, incomplete periods.** Same eight full UTC weeks
  2023-01-30..2023-03-26 as q06; first purchase uses the whole history from 2022-08-18 so a player
  who bought before the window is not "new" in it; week assignment is by UTC timestamp. A buyer
  who purchases but has no `player_logged_in` event in the same week could in principle make rate
  >1; in these data no week exceeds 0.305. `item_purchased` rows are not collapsed by timestamp;
  first purchase time is min row time. Ties/equal times do not affect week assignment.
- **Plausible wrong answer and how far off.** Using all distinct buyers in the week instead of
  first-time buyers gives a 2023-01-30 rate of 1,336/3,255 = **41.04%** vs the true 992/3,255 =
  **30.48%** (+10.6 pp, +35% relative); for 2023-02-06 it is 836/1,431 = **58.42%** vs 360/1,431 =
  **25.16%** (+33.3 pp, 2.3x too high).
- **First rows of the answer.**

```
week_start | new_buyers | wau  | new_buyer_rate
2023-01-30 | 992        | 3255 | 0.3048
2023-02-06 | 360        | 1431 | 0.2516
2023-02-13 | 257        | 1119 | 0.2297
2023-02-20 | 158        | 862  | 0.1833
```

### q12. At what player-local hour do players log in?

- **Who asks and why.** Community manager / live-ops scheduling weekly: when are players actually
  online in their own time, to time events, maintenance and posts; UTC-hour reports would mislead
  a globally distributed player base.
- **Definition and source.** Count of `player_logged_in` events by hour of `Time` (the player's
  local timestamp supplied in every event table), share of all logins in the eight full weeks.
  The data descriptor and data source note state `Time` is player-local and `Time_utc` is UTC.
- **Choices about dirt, edges, time zones, incomplete periods.** Window is the same eight full UTC
  weeks 2023-01-30..2023-03-26, assigned by UTC cutoff then bucketed by the local `Time` hour.
  `Time` already includes each player's offset at that event; offsets range -10 to +13 hours and
  6 players shift offset (DST), which is preserved event by event rather than fixing a single
  time zone per player. All 24 hours are present (no zero-hour gap); no timezone imputation.
  Missing values none.
- **Plausible wrong answer and how far off.** Using UTC hour shifts the peak from local hour 20
  (2,012 logins, 7.75%) to 17 UTC (1,506, 5.80%); the share of logins in the 18:00-23:59 evening
  block is **40.51%** local vs **32.93%** UTC (-7.58 pp, 19% relative understatement). The local
  quietest hour is 05:00 (183 logins, 0.70%).
- **First rows of the answer.**

```
local_hour | logins | share
0          | 946    | 0.0364
1          | 731    | 0.0281
2          | 463    | 0.0178
3          | 352    | 0.0136
4          | 284    | 0.0109
```
(peak: 20 | 2012 | 0.0775; trough: 5 | 183 | 0.0070)

### q13. How does wellbeing during play differ by game mode (and outside a level)?

- **Who asks and why.** Product/UX researcher weekly: do players feel better in Career, FreePlay
  or Special jobs, and what is the mood of answers given at login/menu outside a level?
- **Definition and source.** In-game Wellbeing prompt responses (LastStudyPromptType =
  'Wellbeing') by `CurrentGameMode`: Career, FreePlay, Special, Challenge if any, plus
  "No level (menu/login)" for the raw string `'None'` and NULL. Mean and median on the 1-1000 VAS;
  question wording and instrument from the data descriptor, game mode values and 'None' code from
  the codebook.
- **Choices about dirt, edges, time zones, incomplete periods.** Whole study period; each answer is
  an event, so responses are pooled (each response counts once), not averaged per player first.
  `CurrentGameMode = 'None'` (a **string**, not NULL — it appears in the raw exit and prompt data)
  and NULL are merged into "No level (menu/login)", never treated as a mode. NULL `response`
  excluded. No mode has an implausible count; Challenge has no Wellbeing answers in this dataset
  (so 4 rows, not 5). Ordering is fixed by answers desc then mode name.
- **Plausible wrong answer and how far off.** Treating `'None'` as an invalid mode and dropping
  those rows (or filtering `CurrentGameMode IS NOT NULL`) drops 22,810 of 171,145 Wellbeing
  answers (**13.3%** of answers and 5,782 distinct players who gave at least one) and raises the
  remaining overall mean from **760.20 to 770.73** (+10.5 points), hiding the low-mood login/menu
  group (691.70). Another wrong answer mixes all six prompt types and compares means on different
  constructs (pooled mean ~801 vs Wellbeing 760).
- **Answer.**

```
game_mode              | answers | players | mean_score | median_score
Career                 | 134932  | 8373    | 768.58     | 803.0
No level (menu/login)  | 22810   | 5782    | 691.7      | 711.0
Special                | 7381    | 1555    | 777.16     | 820.0
FreePlay               | 6022    | 758     | 811.13     | 888.0
```

### q14. What do the six in-game survey prompts report, and how strong is the ceiling effect?

- **Who asks and why.** Research lead and UX researcher weekly: compare the six psychological
  states, check the 1-1000 VAS ceiling (1000 is a large spike), and know how many players each
  prompt reached.
- **Definition and source.** Per `LastStudyPromptType` (Wellbeing, Enjoyment, Focus, Autonomy,
  Competence, Immersion): non-null responses, distinct players, pooled mean, median, share of
  responses exactly 1000, share below 300 on the 1-1000 VAS. Prompt texts and VAS endpoints from
  the data descriptor; type labels from the codebook.
- **Choices about dirt, edges, time zones, incomplete periods.** Whole period; no time truncation
  (response distributions are not time-sensitive here). NULL responses (28,669; 4.08% of events)
  are excluded from all score columns; `count(*) FILTER` conditions on response score therefore
  exclude NULL automatically. Responses are pooled across players (one response = one weight),
  not averaged per player; type order by mean_score desc then name for fixed output. All scores
  are in [1,1000] — no impossible out-of-range values found.
- **Plausible wrong answer and how far off.** Treating the 28,669 NULL responses as zeros (or
  using `AVG(coalesce(response,0))`) drops the pooled mean from **801.17 to 768.46 (-32.7 points,
  -4.1%)**; averaging per-player means and then averaging players gives **788.86** (-12.3 points).
  Reporting only `count(*)` as answers overstates response volume by 28,669 (+4.26%).
- **Answer.**

```
prompt_type | answers | players | mean_score | median_score | share_at_1000 | share_below_300
Competence  | 68194   | 5858    | 846.84     | 898.0        | 0.2191        | 0.0099
Enjoyment   | 148732  | 8522    | 839.35     | 877.0        | 0.1836        | 0.0078
Autonomy    | 68887   | 5871    | 805.39     | 852.0        | 0.1789        | 0.0218
Immersion   | 68663   | 5853    | 795.08     | 845.0        | 0.166         | 0.0279
Focus       | 147919  | 8497    | 789.99     | 845.0        | 0.162         | 0.0351
Wellbeing   | 171145  | 8761    | 760.2      | 797.0        | 0.1326        | 0.0358
```

### q15. How many players unlocked and claimed each cosmetic reward, and do the counts reconcile?

- **Who asks and why.** Study operations / community rewards manager weekly: are the five
  participation cosmetics being unlocked and claimed as intended, and which reward is most popular?
- **Definition and source.** Per `RewardId`: unlock events and distinct unlockers from
  `study_reward_unlocked`; claim events and distinct claimers from `study_reward_claimed`. The data
  descriptor states one cosmetic is unlocked every 12 answered questions and that five items exist;
  the codebook defines RewardId and the two events ("unlocked ready to be claimed" vs "claims the
  reward so they can start using it").
- **Choices about dirt, edges, time zones, incomplete periods.** Whole period of the reward tables
  (2023-01-31..2023-03-29/31 UTC). Events are not time-bucketed and no timezone conversion is
  needed. `claim_events` equals distinct (pid, RewardId) claim pairs here (17,126), while
  `unlock_events` (9,623) contains repeated unlock rows for the same player-reward (8,895 distinct
  pairs). We report event and distinct-player counts side by side instead of forcing a claim to
  match an unlock; the mismatches are real data dirt (3,926 claimers vs 2,340 unlockers; 8,433
  claimed player-reward pairs have no unlock record; 202 unlocked pairs have no claim record).
  Reward amounts/currency are not in scope. Fixed order claim_events desc, RewardId.
- **Plausible wrong answer and how far off.** Computing a "claim rate" as total claims / total
  unlocks gives **17,126 / 9,623 = 1.78 (178%)**, impossible if every claim required an unlock;
  the true matched player-reward pairs are 8,693 of 17,126 claims (**50.8%** of claim pairs have a
  matching unlock); **8,433 claim pairs (49.2%) have no unlock record at all**. Counting claimers
  from claim events without DISTINCT would overstate by the exact match here (claim pairs are
  already unique), but treating claims as proof of unlock inflates unlockers 2,340 to 3,926
  (+68%).
- **Answer.**

```
reward_id   | unlock_events | unlockers | claim_events | claimers
-2007725099 | 2301          | 2074      | 3915         | 3915
-2007725098 | 2067          | 1852      | 3557         | 3557
-2007725097 | 1914          | 1740      | 3361         | 3361
-133387280  | 1748          | 1636      | 3207         | 3207
1207648699  | 1593          | 1593      | 3086         | 3086
```

## Hard questions (q16-q20)

### q16. How many play sessions were there, how long is a typical session, and how many player-hours?

- **Who asks and why.** Product/ops lead and capacity planner: how long do players stay in one
  sitting, how many sessions, and how big is total play time? This decides maintenance windows,
  session-based event timing and server capacity.
- **Definition and source.** A session is one game launch that ended with an `exited_game` event;
  its length is the game's own `CurrentSessionLength` (whole minutes elapsed since launch in the
  current play session), as defined in the codebook. A valid play session is restricted to
  0..1440 minutes (up to 24 hours) because the codebook says the counter keeps running while the
  game is left open and a handful of exits carry multi-day values; median, mean, 90th percentile
  and total hours are over those valid sessions. No derived inactivity sessionization is used
  because no session id exists and the game's own counter is authoritative.
- **Choices about dirt, edges, time zones, incomplete periods.** Whole available exit period
  2022-08-18..2023-03-31; `exited_game` 105,869 rows, 14 with NULL CurrentSessionLength,
  5 negative (down to -614, impossible), 6 above 1440 (max 7,310 min), leaving 105,844 valid
  sessions. Negative and >24h values are excluded; total effect of including the 6 long ones is
  +346.2 h (153,728.8 vs 153,382.6, only +0.23%) and shifts median from 53.5 to 54.0, so the
  choice is disclosed. No timezone needed; time values are durations. Sessions still ongoing at
  data end (no exit event) are not counted, so this counts completed sessions, not in-flight ones.
  Duplicate exits: one (pid, Time_utc) repeat globally, negligible and consistent with one exit.
- **Plausible wrong answer and how far off.** Reporting the mean as the typical session length
  gives **86.9 min vs the median 53.5 min (+62.4%)**, because very long exits pull the mean; using
  `CurrentSessionLength` at `job_completed` (Career median 61.0 min) as "session length" is
  **+14.0% / +7.5 min** too high and measures since launch at job end, not a session. Counting
  `player_logged_in` events as sessions gives 113,004 vs 105,844 valid exits (+6.8% more
  "sessions") with no duration. Alternate Python loop (q16_b.py) matches all five values exactly.
- **Answer.**

```
sessions_valid | median_minutes | mean_minutes | p90_minutes | total_hours
105844         | 53.5           | 86.9         | 199.0       | 153382.6
```

### q17. Is the voluntary menu mood report different from the in-game Wellbeing prompt? (paired players)

- **Who asks and why.** Research lead / behavioral scientist: the menu item is volunteered at most
  every 30 minutes while the prompt appears at random at most six times per hour. Does the
  voluntary measurement attract lower mood, or can the two be used interchangeably? Decision:
  whether to report menu mood alongside prompt mood or treat them as different instruments.
- **Definition and source.** For players who have **both** at least one non-null in-game Wellbeing
  prompt answer and at least one non-null `mood_reported` answer: per-player mean on each source
  (pooling that player's own responses), then the mean/median of the within-player difference
  (menu minus prompt). Both are the same Wellbeing item with the same 1-1000 VAS and endpoints
  according to the data descriptor; `mood_reported` is the menu "Tell us how you're feeling"
  button and is always Wellbeing (codebook). Paired analysis avoids the different player mix of
  the two sources.
- **Choices about dirt, edges, time zones, incomplete periods.** Whole period 2022-08-18..2023-03-28
  for the two response tables. NULL responses excluded from both sources (mood_reported has 0
  NULL; prompt Wellbeing has 6,657 NULL of 177,802 events). Only players with both sources are
  in the paired sample (5,136 of 8,761 prompt Wellbeing players and 5,851 menu players), so the
  answer describes the overlap, not all players. Each source's per-player mean is unweighted by
  number of answers within the player, so a player with 500 prompt answers does not dominate a
  player with 5; the overall means are means of 5,136 paired player means, not pooled response
  means. Difference is computed within player before averaging; no time matching of menu and
  prompt answers is done (the question is about measurement source, not same-minute effects).
  Time zone irrelevant.
- **Plausible wrong answer and how far off.** Comparing unpaired overall means across sources
  (menu 745.81 vs prompt Wellbeing 760.20) gives a gap of **-14.39 points**, whereas the paired
  player difference is **-6.54 points** (median -0.48): the naive unpaired answer is **2.20 times
  too negative** (+7.85 points of false gap). The matched players' prompt mean (744.63) is also
  lower than the all-prompt mean (760.20), showing the overlap is a lower-mood subgroup. Equal
  alternate Python calculation in q17_b.py.
- **Answer.**

```
players_both | mean_menu | mean_prompt | mean_paired_difference | median_paired_difference
5136         | 738.09    | 744.63      | -6.54                  | -0.48
```

### q18. At each player's last exit, what is the credit balance distribution and how concentrated is the money supply?

- **Who asks and why.** Game economy designer and finance/accounting analyst: how many credits are
  outstanding, is a typical player cash-poor while a few hold almost everything, and is the
  mean usable for the economy report? Decision: whether balances need caps/clean-up and whether
  to report median instead of mean.
- **Definition and source.** For each player, latest `exited_game` row with non-null
  CurrentCreditAmount (the latest observed balance at a game close; tie on Time_utc broken by
  higher balance, and no tie has different balances in these data). Report players, median, mean,
  total credits, count >= 1,000,000 and share of total credits held by the top 1% of players
  (ceil(0.01*n) largest balances). Credits, balance variable and "earned in gameplay/spent in
  store" from data source note and codebook; concentration of money supply terminology from
  virtual-economy textbook (from memory, **not looked up**). There is no credit price/earnings
  event, so total balance is the only currency stock observable.
- **Choices about dirt, edges, time zones, incomplete periods.** Whole data period; only exits with
  a non-null balance (14 NULL exits excluded; player must have exited; 10,834 distinct players of
  11,080). Latest exit per player rather than all 105,855 exits, because repeated exits weight
  heavily active players (q wrong answer quantifies). No timezone needed. Balances include 0 and
  extreme values; they are not clipped because extremes are the finding, but median/mean/total/
  share are shown together. One duplicated (pid, Time_utc) exit key has the same balance, so
  latest-row tie does not matter. Values are nonnegative in these data (min 0; max 9,999,988,000
  at latest exit).
- **Plausible wrong answer and how far off.** Reporting the **mean** as "the typical balance" is
  **1,872,929.1 vs the median 675** — the mean is **2,775 times** the median because five players
  hold >=1 billion credits; 57 players (0.53%) hold >=1 million and the top 1% hold **99.6418%**
  of all 20.29 billion credits. Using all exits instead of each player's last exit gives median
  1,357 (+101% vs 675), mean 1,233,485.6 (-34%), and total 130.57 billion (6.4x the 20.29 billion
  last-exit stock). Equal alternate Python calculation in q18_b.py.
- **Answer.**

```
players | median_balance | mean_balance | total_credits     | players_ge_1m | top_1pct_share
10834   | 675.0          | 1872929.1    | 20291313837.32    | 57            | 0.996418
```

### q19. For completed Career jobs, how long does a job take, and which levels take longest?

- **Who asks and why.** Level designer / game-balance analyst: which Career levels are slogs and
  should be shortened or re-tuned, and what is the typical time to finish a job? Decision:
  level-length balancing and player guidance. This is not the same as total game session length.
- **Definition and source.** For each **deduped** Career `job_completed` (distinct pid, Time_utc,
  LastJobCompleted): minutes from the latest prior entry into that same job by that player
  (`job_started` or `job_resumed` with CurrentGameMode='Career', time <= completion) to the
  completion timestamp; valid elapsed 0..1440 minutes; per job median and 90th percentile; top ten
  longest medians. Codebook: job = full level, `job_started` = first start of a job,
  `job_resumed` = starts/resumes a job already begun, `job_completed` = completes a job in its
  entirety. Attempt-based job-duration definition from game analytics practice, from memory,
  **not looked up**; the event pairing is from the codebook event meanings.
- **Choices about dirt, edges, time zones, incomplete periods.** Whole period. Completion bursts
  are collapsed by (pid, Time_utc, LastJobCompleted) (Career raw 135,649 -> 134,769 distinct
  completions; 132 have no prior entry in data and are dropped by the inner join, ASOF LEFT JOIN
  null filter). Only Career mode is included (job_resumed exists only in Career in these data);
  FreePlay/Special/Challenge excluded because their mode and replay rules differ. Latest prior
  entry of either type is used, so resume after a break resets the clock to the re-entry rather
  than counting days away; elapsed <0 impossible and none found; elapsed >1440 min (30 jobs, up
  to long left-open sessions) excluded from medians (their effect on median is tiny, and they
  represent leaving the game open, not play). There is no session id, so the pairing relies on
  event order; timestamps are UTC and timezone cancels in a difference. 132 completions without a
  matching prior start/resume (0.1% of Career completions) cannot get a duration and are omitted
  only from this duration question. Fixed order median desc, job, LIMIT 10.
- **Plausible wrong answer and how far off.** Using `CurrentSessionLength` at `job_completed` as
  "how long the job took" gives Career median **61.0 min vs the correct job median 24.8 min
  (+146%, 36.2 minutes too long)** because it counts everything since game launch, including
  menus and other jobs in the same session. Using only `job_started` as the entry (ignoring
  `job_resumed`) gives median **28.5 min (+14.9%)** and undercounts completions matched 116,632
  vs 134,607 valid matched jobs. Equal alternate SQL using join + window (q19_b.sql) reproduces
  the same ten rows and values.
- **First rows of the answer.**

```
job                           | completed_jobs | median_minutes | p90_minutes
NATIONALPARK_TREEHOUSE        | 2231           | 82.3           | 185.4
SEATEMPLE                     | 1276           | 77.8           | 257.7
RECREATIONGROUND_PLAYGROUND   | 6030           | 77.0           | 157.7
SUBWAY_SUBWAYPLATFORM         | 1608           | 76.4           | 239.1
FIRESTATION_FIRESTATION       | 3920           | 73.3           | 153.3
```

### q20. Does the "one reward per 12 answered questions" rule hold for the first six unlocks?

- **Who asks and why.** Study operations / incentives manager: is the reward schedule delivering
  the intended participation incentive (evidence that the 12-question cadence works), and why do
  some players receive more than the five cosmetics the paper says exist? Decision: whether to
  trust reward counters for study compliance and whether to cap/clean reward events.
- **Definition and source.** For each player, order `study_reward_unlocked` events by
  (Time_utc, RewardId) and number them 1..6; count `study_prompt_answered` events for that player
  with Time_utc <= unlock time (answer at same timestamp is the triggering answer, since the
  reward fires when answering). Rule = 12 answered questions per unlock; share within one of
  12 * rank tolerates one-question edge/order jitter (not exact 12). Reward rule (every 12
  questions, five items) from the data descriptor; unlock/answer events from the codebook.
- **Choices about dirt, edges, time zones, incomplete periods.** Whole study period; all
  `study_prompt_answered` events are counted as answered questions, including the 4.08% with
  NULL response, because the game counts answered prompt events as participation; counting only
  non-null is quantified as a variant (median unchanged, share within ±1 for rank 1 becomes
  0.8312 vs 0.8060). Unlock events are only available from 2023-01-31 (telemetry switch), so
  early answers before that date are included in the count if the player unlocked after the
  switch; this is intentional since the counter accumulates participation (and explains some
  unlocks with answers before switch? minimum 0 answers: 4 players unlocked with 0 recorded
  answers at switch). `<=` vs strict `<` changes median from 12 to 11 at rank 1 (0.8171 vs 0.8060
  within ±1), hence the ±1 tolerance and the explicit `<=` choice. Ranks 1..5 are the documented
  five rewards; rank 6 is an over-rule row to show the break. Median is standard median; share
  within ±1 is a mean indicator over players reaching that rank. Time zone irrelevant within one
  player (all timestamps comparable; UTC used consistently).
- **Plausible wrong answer and how far off.** Demanding exact equality `answers_before = 12 *
  rank` (no tolerance) gives only **47.65%** of rank-1 players at exactly 12 vs **80.60%** within
  one question (1,115 of 2,340 exactly 12; 599 at 11 and 172 at 13, reflecting same-second order
  and off-by-one logging); for rank 5 it is 41.64% exact vs 73.53% within one. At rank 6 the
  rule clearly breaks: 241 players reach a 6th unlock, median 59 answers before it vs the
  expected 72, only **1.24%** within ±1 (expected 72), and the maximum is 15 unlocks for a
  player (108 players reach 7th, 83 8th, 46 10th etc.) despite the descriptor's five items.
  Using strict `<` instead of `<=` gives median 11 at rank 1 instead of 12 (0.8171 within ±1).
  Equal alternate Python calculation with bisect in q20_b.py.
- **Answer.**

```
unlock_rank | players | median_answers_before | share_within_one_of_rule
1           | 2340    | 12.0                  | 0.806
2           | 1924    | 24.0                  | 0.8129
3           | 1723    | 36.0                  | 0.7615
4           | 1557    | 48.0                  | 0.738
5           | 1424    | 60.0                  | 0.7353
6           | 241     | 59.0                  | 0.0124
```

## Alternate counts

Eight second ways were computed and checked against the primary answers:

| Primary | Alternate | Shape | Result |
|---|---|---|---|
| q01 | `hand/q01_b.py` | plain Python loops over the 14-day login/first-login rows | identical 14 rows |
| q06 | `hand/q06_b.py` | plain Python loops over the 8-week slices, week key in Python | identical 8 rows |
| q08 | `hand/q08_b.sql` | single event union with conditional `count(DISTINCT pid) FILTER` | identical 38 rows |
| q16 | `hand/q16_b.py` | sorted Python list, median/mean/linear percentile | identical one row |
| q17 | `hand/q17_b.py` | Python per-player sum/count dictionaries and paired means | identical one row |
| q18 | `hand/q18_b.py` | Python loop over all exit rows keeping latest balance, sorted top-1% sum | identical one row |
| q19 | `hand/q19_b.sql` | join + `QUALIFY row_number()` latest entry instead of ASOF | identical 10 rows |
| q20 | `hand/q20_b.py` | Python answer lists + `bisect_right` per unlock | identical 6 rows |

All eight match the primary values numerically; no discrepancy required choosing between them.
The SQL alternates use the same `{data}` placeholder as the primary SQL files, so `hand.py DATA_DIR
q08_b q19_b` runs them; the Python alternates take `DATA_DIR` as their only argument.
