# Plan: Build Travel Scout v1

**Goal:** v1 as described in `PROJECT_SUMMARY.md`, passing the 2-week side-by-side with the monitor on the Europe 2027 return.

**Approach:** one stage at a time. Move on only when the "Done when" line is true. Each finished stage gets a short "Write-up:" under it.

- **Logic first:** rules you can state up front (Brief limits, Proposal building, dropping options that are beaten on both points and cash, repeat alerts, call budget) are built test-first.
- **Infrastructure after:** infrastructure and configuration are built first, then tested, and the deploy is verified.
- **Local before hosted:** the engine runs locally against fixtures before anything is hosted, so the hard part is proven before the UI is built.

## Stages

### 0. Set up and check facts
- [ ] `git init`, add `CLAUDE.md` pointing to the summary, glossary, ADRs and this plan.
- [ ] Recheck seats.aero limits and terms (last checked 2026-12-26).
- [X] Find a web search tool for Positioning. Bedrock has no server-side web search, so Firecrawl's API is used (ADR 0004).
- [X] Decide how `award-search-mcp`'s search code is shared: copy `search.py` in and note the commit.
- [ ] Get a Firecrawl API key for Travel Scout, store it as a secret, and find the dollar price per credit to set its share of the $25 cap.
- [ ] Check that Firecrawl's Google Flights and Booking.com sources answer for the Europe Brief (a Nice → Rome fare, a night in Rome, NYC → LAX).
- [ ] Build the Transfer Partner list for Chase, Amex and Capital One, and check whether the monitor's `american` and `alaska` searches are reachable.
- [ ] In `seats-aero-monitor`, turn off the GitHub cron backup (ask in that repo first, per its CLAUDE.md).

**Done when:** every item has an answer written under it, and the Transfer Partner list has a "last checked" date.

### 1. The Brief
- [X] A Brief with every required and optional field from the summary, including Booking Groups, Acceptable Cabins, a Points Limit per cabin, Stretches and Reach at both ends.
- [X] Validation that rejects a Brief code can't check (a missing limit, an empty Booking Group, "arrive by" before "leave no earlier than").
- [X] Versions: changing a Brief creates a new version that needs approval.

**Done when:** tests pass for the Europe Brief (6 Travelers, mixed Acceptable Cabins) and a solo Brief, and invalid Briefs fail with a clear reason.

**Write-up:** Done 2026-12-27 in PR #17 (issue #2), 27 tests, built test-first. The Brief, `validate()` and `BriefHistory` are in `src/travel_scout/brief.py`. `validate()` returns every reason at once. Besides the checks above, it also rejects a missing owner ID, no Booking Groups, a Traveler in two groups or listed twice, and any negative limit or Stretch. A Points Limit is only required for cabins some Booking Group accepts. One-way is enforced by shape: there is no return field. Tests run with sockets blocked, and the Europe and solo Briefs in `tests/briefs.py` use made-up data. Open: approving an older version again makes it the running one, which works as an undo. Decide whether to keep that before Briefs are stored. Fixed 2026-12-27 (branch `fix-picks-size-and-stretch`): seen live, "premium for 60k-70 per seat" was read as a Points Limit of 60,000 with a Stretch of 70,000, so seats up to 130,000 passed and were labeled stretched. `PointsLimit.stretch` and `CashLimit.stretch_usd` still hold how far the limit bends; the chat now asks the model for the top instead (`points_stretch_up_to`, `cash_stretch_up_to`: "60k-70k" is a limit of 60,000 and a top of 70,000) and code keeps the difference. Limits in the same message are read first; a top below its limit, or with no limit yet, is left out with a note in the thread. When a limit changes later the Stretch amount is kept, and the card shows the new top. The Brief card reads "60,000 points per seat, Stretch up to 70,000". Stored Briefs aren't changed: restate the limit in the thread to make a corrected version.

### 2. Search and the call budget
- [X] One shared interface for award sources. seats.aero is the first source.
- [X] A search list runner that splits 600 calls a day between running Briefs and never goes over.
- [X] A record of every search and its result, so nothing is repeated without reason.

**Done when:** tests show the runner stopping at its budget, splitting it between two Briefs, and treating "the call failed" differently from "no seats". No network calls in tests.

**Write-up:** Done 2026-12-27 (issue #5), 11 tests in `tests/test_search_runner.py`, built test-first at the Engine seam with a fake clock. The search record is the budget's ledger: today's calls are counted from it by UTC date, so the 600 resets at midnight UTC. Each running Brief's share is 600 split evenly (`Engine.call_share`, rounded down, so 7 Briefs get 85 each and 5 calls go unused). A Brief searches while it is under its share and the day is under 600, so a Brief approved late in the day only gets what is left. Each record holds the search, the time and the outcome: seats, no seats or failed. A failed call counts against the budget and keeps the last seats that search found, while "no seats" clears that search's seats only (see the Stage 5 write-up). Booked and Stop end a Brief (`Engine.booked`, `Engine.stop`) and its share goes to the others at once. A Brief ends by itself on the first UTC day after "arrive by" plus its Stretch, checked when searches run. Open: the runner still makes one search per Brief from its route and dates. Choosing searches and skipping needless repeats from the record is the Plan step (Stage 4). Fixed 2026-12-27 (branch `fix-picks-and-repeats`): seen live, one pick ran every 2 minutes. An identical search now waits the repeat interval, `Engine(repeat_interval=...)`, default `REPEAT_INTERVAL` = 6 hours, after its last answered call (seats or no seats); a failed call stays due and is tried again on the next run, after any other due search has had its turn. Of the searches due, the one tried longest ago runs first (never-tried first, then pick order). When every search a Brief has got an answer within the interval, the Brief makes no call that run and the rest of its share goes unused; repeats never fill the budget. The Brief's own route search, used without picks, follows the same rule. Budget tests in `tests/test_search_runner.py` set the interval to 0 so they can spend a whole share.

### 3. Building Proposals
- [ ] Combine flights into Proposals: every Booking Group on the same flights, in an Acceptable Cabin, through a program its cards transfer to, within the Points Limit or its Stretch.
- [ ] Seats left against seats needed.
- [ ] Drop Proposals beaten on both points and cash. Sort the rest by points.
- [ ] "Or" lines for cheaper Acceptable Cabins, "stretched" and "separate tickets" labels, the minimum layover, and Cash Limit status.
- [ ] The "copy for the group" text.

**Done when:** tests cover a 6 × 1 and a 3 × 2 split, a group whose cards reach no program with seats, a sold-out cabin, and a Proposal beaten on both points and cash.

### 4. Planning (first agent step)
- [X] The daily Plan step: given a Brief, the search record and the budget, choose the day's searches within the Reach.
- [X] Runs locally against the Europe Brief with recorded responses.

**Done when:** on the Europe Brief, the plan covers the monitor's two searches plus other airports and dates within the Reach, and stays within budget. Several runs are compared in an eval.

**Write-up:** Done 2026-12-27 (issue #8), built test-first: 14 tests at the Engine seam in `tests/test_search_picks.py`, 5 for the Bedrock adapter, 2 for seats.aero sources, and an eval in `tests/test_search_picks_eval.py`. GLOSSARY.md keeps "Plan" for Travel Tabby, so the code calls the step "search picks": `Engine.pick_searches()` asks the model once per running Brief per UTC day and `Engine.todays_searches()` shows what was kept and why anything was refused. The prompt (`search_picks.prompt_for`) gives the Reach airports, the dates through "arrive by" plus its Stretch, the programs the Booking Groups' cards reach, the calls left and the search record. Code (`search_picks.check_picks`) refuses a pick outside the Reach, outside those dates, through a program no Booking Group's cards reach, picked twice, or past the calls left, in the model's order. The model picks routes, dates and programs; cabins always come from the Booking Groups. `AwardSearch` gained `programs` (empty means all), sent to seats.aero as `sources`. The runner works through the day's picks in turn; with no picks (the model failed, its reply was unreadable or everything was refused) it searches the Brief's own route. A failed model call keeps nothing, so a second run that day asks again. The Bedrock adapter (`src/travel_scout/bedrock.py`) uses the Converse API with `maxTokens` set; the model is `TRAVEL_SCOUT_MODEL_ID` or `us.anthropic.claude-sonnet-5-5`. The eval runs three days of made-up recorded replies on the Europe Brief with LHR, AMS and MAD added to the Reach at the start (the monitor searches LHR), and checks each day covers NCE to LAX and LHR to LAX on July 17 in premium economy, tries other airports and dates, and spends exactly the Brief's 600 calls on accepted picks only. Open: the spend switch (issue #12) should skip `pick_searches`; recording real replies from Bedrock for the eval needs AWS access and a human to check them before they're committed. Fixed 2026-12-27 (branch `fix-picks-and-repeats`): seen live, picks made at 00:05 UTC for version 1 (no Reach) kept driving searches after version 2 added Reach airports, because picks were made once per Brief per UTC day. Picks now belong to the approved version: `SearchPicks` keeps the Brief they were picked for and the programs its cards reached, and `Engine.todays_searches` counts them only while the day, the running Brief (any change: Reach, dates, cabins, limits, preferences) and the reachable programs all still match. Otherwise the next `pick_searches` asks the model again that same day, with the calls left today, and until it succeeds the runner searches the new version's own route, never the old picks. Picks stored before this change have no Brief, so the first run after deploy picks again. The prompt used to say "fewer, well-chosen searches are refreshed more often", which matches the live reply of 1 pick for a 600-call share; it now says each search runs at most once every 6 hours, that calls not picked go unused, and to pair every origin airport with every destination airport across whole-range and single-day dates, up to the calls left. The eval now runs every 2 minutes from 06:00 to midnight UTC and checks each accepted pick ran at 06:00, 12:00 and 18:00 only, instead of spending all 600 calls. Fixed 2026-12-27 (branch `fix-picks-size-and-stretch`): seen live on a Brief with 11 start and 15 end airports, the "pair every origin with every destination" prompt made the model write exactly 16,000 output tokens, the `MAX_TOKENS` cap; the cut-off JSON was refused whole as unreadable. Three changes. (1) seats.aero's cached search takes comma-separated `origin_airport` and `destination_airport` (https://developers.seats.aero/reference/cached-search), so an `AwardSearch` now has `origins` and `destinations` (sets of codes; one code is still fine) and one call covers several airports. The budget still counts one call per search; repeat-interval identity is the whole search, airports included; the Reach check refuses a pick if any of its airports is outside; seats match a search when their route is one of its airport pairs. Storage keeps a search under `origin` / `destination` as comma-joined text, so one-airport searches stored before keep their key. (2) The reply is a few picks, `{"picks": [{"origins", "destinations", "dates": [[first, last], ...], "programs"}]}`: at most `MAX_PICKS` (12) picks of at most `MAX_DATE_RANGES` (6) ranges, refused past that. Code expands each pick into one search per date range, split into calls of at most `MAX_ROUTES` (25) airport pairs, since seats.aero returns at most 1,000 results a call; a result with `hasMore` is logged as a warning and the rest left out (paging would spend uncounted calls). The largest reply allowed at the live Brief's size is under 16,000 characters, about 4,000 tokens. (3) The Bedrock adapter raises `ModelError` when `stopReason` is `max_tokens`, logging "Model reply cut off at the token cap" with the token count and no content, so search picks falls back to the Brief's own route like any failed model call.

### 5. Positioning
- [X] Positioning on both ends: an award search for flights first, then a Google Flights cash fare through Firecrawl. Stays from Booking.com. Trains estimated by web search, labeled as estimates, with source links.
- [X] Saved prices: fares and stays for 24 hours, train estimates for 7 days.
- [X] Extra nights counted and priced.
- [X] Only for Proposals that make the list, so the model isn't called when nothing changed.

**Done when:** a Rome → NYC Proposal shows Nice → Rome travel, extra nights, and NYC → LAX, each part with its cost and source.

**Write-up:** Done 2026-12-27 (issue #9), built test-first: 23 tests at the Engine seam in `tests/test_positioning.py`, 2 at the Proposal builder seam, and 20 for the Firecrawl adapter in `tests/test_firecrawl.py` against made-up API-shaped responses. `Engine.build_proposals` now skips a Brief whose Brief, award seats and Transfer Partners are unchanged since the last build, so no model call or price lookup is made. Otherwise it builds award Proposals, then prices Positioning for those that need it (`positioning.py`). The model is asked once per build to pick, for each end, flight or train and the day, within the days allowed (start: "leave no earlier than" to the award day; end: the landing day to "arrive by" plus its Stretch); anything it gets wrong falls back to flying on the award day, and so does a failed model call, after which the next build asks again. Code does the rest: a Positioning flight is searched as an award first (one seats.aero call, recorded and counted against the Brief's share, skipped once the share is spent) and needs every Booking Group to fit; otherwise the cheapest Google Flights fare that fits. Every Positioning flight is labeled "separate tickets" and must land at least 4 hours before the award flight leaves, or leave at least 4 hours after it lands; if none fits on the award day, the day before (or after) is tried, and the overnight is an extra night. Extra nights are priced from Booking.com near the airport for every Traveler (rooms for two). Train estimates are per seat times the Travelers. Prices are saved in Storage across Proposals and Briefs, found or not, for 24 hours (fares, stays) or 7 days (trains); failed calls aren't saved. A Proposal's cash and Cash Limit status now include every part, listed by `Proposal.cash_lines`; a part with no price makes the status "unknown: no price found for ...". Points include award Positioning. Before Positioning is priced, only a Proposal that needs none may drop another; after pricing the usual drop applies. Positioning after "arrive by" but within its Stretch is labeled "stretched". The Firecrawl adapter (`firecrawl.py`) reads `FIRECRAWL_API_KEY` on every call and counts credits in `credits_used` (5 a Google Flights or Booking.com call, 2 a web search at today's prices). For trains, the model reads the search results and gives a USD estimate; only links the search returned are kept as sources. `AwardSeat` now carries `arrives_at` from seats.aero. Fixed 2026-12-27 (branch `fix-seats-union`, 6 tests in `tests/test_engine_seats.py`): a Brief's current seats are what each of its distinct searches (route, dates, cabins, programs) last found, together, so Proposals use every search across the Reach and a repeat search finding the same seats rebuilds nothing. Storage keeps one entry per search (`FoundSeats`; DynamoDB `BRIEF#{id}` / `SEATS#{search}`, so the jobs' role gained `dynamodb:DeleteItem`). A flight found by two searches is taken from the latest. Stale seats: only seats leaving from today (UTC, and not before "leave no earlier than") through "arrive by" plus its Stretch count, and a search whose whole date range falls outside those days is forgotten when Proposals are built. Open: the "copy for the group" text doesn't list Positioning yet; stays are searched by airport code ("FCO airport"), not checked against a real Booking.com answer (Stage 0).

### 6. AWS
- [ ] CDK stack: storage, scheduled Plan and Search, a single-user login, email.
- [ ] $25-a-month budget with an 80% alarm, and a switch at 100% that stops agent steps while searches keep running.

**Done when:** a deployed run completes Plan → Search → Proposals on a Brief, and the spending switch is shown to work in a test.

### 7. Chat and the grill
- [ ] One thread per Brief: prompt, follow-up questions, Brief card, Approve.
- [ ] The grill asks for every missing required field, including each Booking Group's Acceptable Cabins and cards.
- [ ] Questions from the agent when it hits a Stretch, appearing in the thread, plus Booked and Stop.
- [ ] Works on a phone.

**Done when:** the Europe prompt from the grilling session produces an approved Brief through the chat, and a vague prompt ("a good deal") gets a follow-up question instead of a guess.

### 8. Alerts and summaries
- [ ] An instant email when a Proposal makes the list, with a link to the thread.
- [ ] A weekly summary, even when nothing is new.
- [ ] No repeat alerts unless the price drops, seats run low, or a flight disappears and comes back.
- [ ] Seat recheck when a Proposal is opened, if the budget allows.

**Done when:** tests cover each repeat-alert rule, and a real test email arrives.

### 9. Side-by-side trial
- [ ] Run the Europe Brief next to the monitor for 2 weeks.
- [ ] Run a second, very different Brief at the same time.
- [ ] Compare what each found.

**Done when:** Travel Scout found everything the monitor found plus at least one bookable Proposal it couldn't, and the second Brief needed no code changes. Then retire the monitor.

## Backlog

Nothing yet.
