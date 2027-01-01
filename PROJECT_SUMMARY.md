# Travel Scout: Project Summary

Date: 2026-12-27
Status: the v1 design agreed in a grilling session on 2026-12-27. v1 is built and deployed, and its live pass begins 2027-01-01 (the side-by-side trial, #16). How each piece was built, and what changed once it ran live, is in `PLAN.md`. Later decisions are in `docs/adr/`: ADR 0005 moved Scout's screens into Travel Tabby as a tab, with Travel Tabby's sign-in; Scout's own page and user pool are gone. This summary replaced `travel-agent-idea-summary.md` in Drive.

See `GLOSSARY.md` for the terms in **bold** and `docs/adr/` for the decisions that are hard to reverse.

## What it is

A travel scout built as an agentic workflow. The **Planner** describes in a chat what a group needs ("six of us, Nice to LA by July 19, premium economy, some will fly economy"). Travel Scout asks questions until the request is exact, writes it up as a **Brief**, and once approved works on its own: it searches award flights, works out the **Positioning** on both ends, and reports **Proposals** the Planner forwards to the group. It never books anything or transfers points.

It's for one person (ADR 0001), separate from Travel Tabby (ADR 0002), runs on AWS with Travel Tabby's stack (ADR 0003), and gets Positioning prices from Firecrawl (ADR 0004).

## Why

- Premium economy award seats home from the summer 2027 Europe trip have been hard to find with the monitor's two fixed searches.
- Searching other airports, dates and programs by hand doesn't scale.
- Another project built on an agentic workflow.

## The Brief

Written through a chat thread: the Planner's prompt, then follow-up questions only where needed, then a card of exact values the Planner approves. Nothing runs before approval. Changing a Brief means chatting more and approving a new version.

**Required:**
- **Travelers**, split into **Booking Groups**. How they're split is the Planner's call (six groups of one, three couples, any mix). Each group lists the card programs it holds (Chase, Amex, Capital One), never balances.
- **Acceptable Cabins** for each Booking Group, in order of preference. The grill asks if the prompt doesn't say.
- Starting point and "leave no earlier than" (Nice, July 17).
- Destination and "arrive by" (LAX, July 19).
- **Points Limit** per seat, one for each cabin.
- **Cash Limit** for all Travelers combined: taxes, fees and Positioning.

**Optional:**
- **Reach** at either end ("European hubs reachable from Nice", "US hubs with a same-day connection to LAX"). Default: the starting and destination airports only.
- A **Stretch** for any limit: how far it can bend without asking.
- Preferences that only affect order, such as "no red-eyes".

**Rules:**
- One-way only.
- Booking Groups and Acceptable Cabins never bend. The Points Limit is strict, and so is "arrive by", apart from any Stretch. The Cash Limit is soft: going over flags a Proposal instead of dropping it.
- Inside a Stretch the agent goes ahead and labels the result "stretched". Past it, the agent asks in the thread, emails a link, and keeps searching within the current limits while it waits.
- A Brief ends when the Planner taps Booked, or by itself once "arrive by" has passed. Pause turns it off until the Planner resumes it (#87).
- Several Briefs can run at once and split the daily call budget evenly. Each thread shows its share.

## How it works

1. **Plan (agent, once a day):** reviews what's been found and searched, and picks the day's searches: airports within the Reach, dates, hubs and **Transfer Partners**.
2. **Search (plain code, no model):** runs those searches through the day, within 600 seats.aero calls a day for all Briefs.
3. **Build Proposals (agent, only when results change):** puts flights together for every Booking Group and adds Positioning on both ends. Positioning flights (like NYC → LAX) are priced both as awards and in cash from Google Flights; when both are found, the award flight gets one Proposal for each, and one beaten on both points and cash is dropped. Stays are priced from Booking.com. Trains are estimated by web search and labeled as estimates, with source links. Prices are saved and reused: fares and stays for 24 hours, train estimates for 7 days.

**Guardrails:**
- It never books or transfers points.
- Only seats in programs a Booking Group's cards transfer to.
- Separate tickets get a label and a minimum layover of 4 hours, or an overnight that counts as an extra night.
- $25 a month for Bedrock, AWS and Firecrawl together. An alarm emails at 80%. At 100%, planning and Proposal building stop and searches keep running.
- The Transfer Partner list (card program → airline program, with ratios) is kept by the Planner, with the date it was last checked. The agent warns when it's more than 90 days old.

## Proposals

One Proposal per set of flights, with every Traveler on the same flights.

- **For each Booking Group:** cabin, program, points per seat, and an "or" line when a cheaper Acceptable Cabin is also available.
- **Points** next to **cash**: taxes and fees, Positioning travel, and extra nights, each part listed separately.
- **Details:** flight numbers, local departure times, stops, Mixed Cabin legs, Last Seen, and a booking link per program.
- **Transfers:** which card transfers to that program and at what ratio. Non-1:1 transfers are labeled.
- **Seats:** seats left against seats needed ("7 left, need 6, tight"), rechecked when a Proposal is opened if the budget allows.
- **Labels:** "stretched", "separate tickets", and Cash Limit status ("about $150 over").
- A fixed warning to confirm seats with the airline before transferring points.
- A "copy for the group" text: for each Booking Group, the flights, program, points per seat and which card to transfer from.

**Order:** a Proposal is dropped if another one costs both fewer points and less cash. The rest are sorted by points, using each group's first-choice cabin. There's no cents-per-point conversion.

**Email:**
- Sent right away when a new Proposal makes the list, stretched ones included.
- A weekly summary is sent even when nothing is new.
- Never the same flight twice, unless the price drops, seats run low (fewer than Travelers + 1), or it drops out of availability and comes back.

## Data

- **Award seats:** seats.aero Pro API, using `award-search-mcp`'s search code. Cached data only. 1,000 calls a day, resetting at midnight UTC, for non-commercial use.
- **Quota split:** the monitor 144 a day (2 searches × 72 runs), Travel Scout 600, and the rest kept for on-demand MCP use. The monitor's GitHub cron backup gets turned off, since it can double the monitor's usage.
- **Positioning:** Firecrawl's API (ADR 0004). Google Flights for cash fares, Booking.com for stays, and web search for train estimates. Claude on Bedrock has no built-in web search, which is why Firecrawl is used.
- **Search code:** `award-search-mcp`'s `search.py` is copied in as the seats.aero source and adapted (no 20-result cap, several cabins). The commit it came from is noted, and fixes are copied across by hand.
- **Transfer Partners:** the Planner's list, shared by all Booking Groups. The monitor today searches `american` and `alaska`, which may not be reachable from Chase, Amex or Capital One. Check when building the list.

## How we'll know it works

- **Side by side:** run with the monitor for 2 weeks on the Europe 2027 return Brief. Pass if it finds everything the monitor finds, plus at least one bookable Proposal the monitor can't (another airport, date or hub). Then the monitor retires.
- **Second Brief:** run a very different Brief from early on (a solo trip somewhere else). If it needs code changes, something is hardcoded.

## Not now

- Choosing a destination ("where should I go?")
- Train fares from a real source (none found yet), and Airbnb
- Round trips
- Transfer bonuses
- The agent updating the Transfer Partner list itself
- A shared link the group can open
- Other users (ADR 0001)
- A Trip Draft handoff into Travel Tabby (ADR 0002)
