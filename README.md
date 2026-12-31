# Travel Scout

An agent that hunts for flight deals on its own. You describe what you're after in a chat ("six of us, Nice to LA by July 19, premium economy, some will fly economy"). Travel Scout asks questions until the request is exact, writes it up as a **Brief**, and once you approve it, it searches through the day. When it finds flights that fit, it emails you **Proposals** you can forward to the group. It never books anything or transfers points.

It's built for one person, the **Planner** ([ADR 0001](docs/adr/0001-personal-use-only.md)). There's no sign-up and no public demo. Terms in bold are defined in the [glossary](GLOSSARY.md).

## The problem

Award seats in the cabin you want are scarce, and they come and go. A monitor that runs the same two searches every few minutes misses the seat that's open from a nearby airport, on the day before, or through a program your cards transfer to. Searching all of those by hand doesn't scale, and an award seat often only works once you add the flight or train that gets you to it (**Positioning**).

## What it does

- **A Brief, written in a chat.** You write a prompt. Travel Scout asks follow-up questions only where something is missing, then shows a card of exact values: Travelers split into **Booking Groups** (who pays with whose points, and which cards they hold), **Acceptable Cabins** in order, dates, a **Points Limit** per seat and a **Cash Limit** for everyone. Optionally there's a **Reach** (other airports worth trying) and a **Stretch** (how far a limit may bend). Nothing runs until you approve the card.
- **Searches it picks itself.** Once a day the model picks the day's searches within the Brief's Reach, dates and the programs your cards reach. Plain code checks every pick and refuses any that fall outside those limits. The searches then run through the day against seats.aero's cached award data, within a fixed daily call budget.
- **Proposals with the whole cost.** Plain code turns the seats it finds into Proposals for every Booking Group: points per seat, taxes and fees, and the Positioning on both ends, priced through Firecrawl (Google Flights for cash fares, Booking.com for stays, a labeled web estimate for trains). A Proposal that costs more points *and* more cash than another is dropped.
- **Email when something new turns up.** You get a Proposal once, unless its price drops, seats run low, or it disappears and comes back. A weekly summary arrives even when nothing is new.
- **Asks before bending a limit.** If one cabin's Points Limit is the only thing between you and a Proposal, it asks in the thread and keeps searching within the current limits while it waits.
- **Cash fares too.** A **Cash Brief** watches cash fares on Google Flights for a route, with an optional Cash Limit.

## Guardrails

- It never books or transfers points, and only shows seats in programs a Booking Group's cards transfer to.
- **The model reads and suggests; code decides.** In the chat, the model only turns your words into values, and code refuses any value you didn't actually give. In planning, the model picks searches, and code checks them against the Brief. The Proposal rules, ranking and alert rules are plain code with no model.
- **A daily call budget.** seats.aero's key allows 1,000 calls a day. Travel Scout's share is 600, split evenly across running Briefs, and the busy jobs switch themselves off when no Brief is running.
- **A spend cap.** $25 a month for AWS, Bedrock and Firecrawl together. An alarm emails at 80%. At 100%, planning and Proposal building stop, and searches keep running.

## Architecture

Serverless on AWS, defined with the AWS CDK in one stack ([ADR 0003](docs/adr/0003-aws-with-travel-tabby-stack.md)).

```mermaid
flowchart LR
    Browser["Phone or browser<br/>(React chat page)"] -->|sign in| Cognito["Amazon Cognito"]
    Browser --> CF["CloudFront + S3"]
    Browser -->|chat| API["API Gateway<br/>(JWT authorizer)"]
    API --> Chat["Lambda: chat"]
    Sched["EventBridge schedules"] --> Jobs["Lambdas: search picks,<br/>searches, build Proposals, alerts"]
    Chat --> DDB["DynamoDB<br/>(one table)"]
    Jobs --> DDB
    Chat --> Bedrock["Amazon Bedrock<br/>(Claude)"]
    Jobs --> Bedrock
    Jobs --> Seats["seats.aero<br/>(cached award data)"]
    Jobs --> FC["Firecrawl<br/>(Google Flights, Booking.com, web)"]
    Jobs --> SES["Amazon SES<br/>(alert emails)"]
```

| Job | When | What |
|---|---|---|
| Search picks | 00:05 UTC daily | The model picks the day's searches; code checks them. Also ends Briefs past their date and turns the busy jobs on or off |
| Searches | every 2 minutes | Plain code runs the picks within the call budget |
| Build Proposals | hourly | Builds Proposals for Briefs whose results changed |
| Alerts | every 10 minutes | Emails new Proposals, Stretch questions and weekly summaries |

- Each job is its own Lambda with its own IAM role, granted only what it touches, and runs one at a time so two runs can't spend the same calls.
- The seats.aero and Firecrawl keys stay in Secrets Manager and are read at run time, never passed through CDK.
- Every resource carries a cost tag, so Cost Explorer can show Scout's share of the account.

**Stack:** Python 3.13 on Lambda · DynamoDB · Claude on Amazon Bedrock · seats.aero API · Firecrawl · Cognito · API Gateway (HTTP API) · S3 and CloudFront · SES · EventBridge · AWS Budgets · AWS CDK (Python) · React and Vite (TypeScript) · pytest, moto and Vitest

**What's next:** Scout's screens are moving into [Travel Tabby](https://github.com/g-dominguez/travel-tabby) as a tab for the Conductor, with Travel Tabby's sign-in, while the agent and its data stay in this stack ([ADR 0005](docs/adr/0005-a-tab-inside-travel-tabby.md)).

## Testing

- **656 tests, no network.** `pytest-socket` fails any test that opens a socket, so tests never call seats.aero, Firecrawl, Bedrock or SES, and never send email. DynamoDB storage is tested against moto.
- **Rules built test-first:** Brief validation, building and ranking Proposals, dropping Proposals beaten on both points and cash, repeat alerts, and the call budget.
- **The model is faked** in ordinary tests. The search-picks eval replays recorded, made-up model replies over several simulated days and checks the picks cover the routes and dates they should, within the budget.
- **Infrastructure:** CDK assertion tests check the synthesized template (roles, schedules, the spend cap, the chat's authorizer).
- **Made-up data only.** seats.aero's terms don't allow publishing its availability data, so every fixture is invented.

## Running it locally

You need [uv](https://docs.astral.sh/uv/) and Node.js.

```sh
uv sync                     # Python dependencies, including the CDK
uv run pytest               # all Python tests
npm --prefix web ci         # the chat page's dependencies
npm --prefix web test       # its tests
```

```
src/travel_scout/   the Engine, Brief and Proposal rules, chat, and the seats.aero, Firecrawl, Bedrock and AWS adapters
infra/              the AWS CDK app: the stack, the chat, the spend cap
web/                the React chat page
tests/              pytest tests and made-up fixtures
docs/               deploy guide, design decisions (adr/), example Brief and Transfer Partner files
```

Deploying your own copy (secrets, the Planner's login, email and the spend cap): see [docs/deploy.md](docs/deploy.md). You'd need your own seats.aero Pro and Firecrawl keys.

## Design docs

- [PROJECT_SUMMARY.md](PROJECT_SUMMARY.md): the v1 design as agreed before it was built.
- [GLOSSARY.md](GLOSSARY.md): the domain language (Brief, Booking Group, Proposal, Positioning and so on), used the same way in the code, chat and docs.
- [PLAN.md](PLAN.md): how each piece was built, with what changed after it went live.
- Architecture decision records:
  1. [Personal use only](docs/adr/0001-personal-use-only.md)
  2. [Standalone, separate from Travel Tabby](docs/adr/0002-standalone-from-travel-tabby.md)
  3. [AWS, with Travel Tabby's stack](docs/adr/0003-aws-with-travel-tabby-stack.md)
  4. [Firecrawl for Positioning prices](docs/adr/0004-firecrawl-for-positioning-prices.md)
  5. [A tab inside Travel Tabby](docs/adr/0005-a-tab-inside-travel-tabby.md)

## Related

- [award-search-mcp](https://github.com/g-dominguez/award-search-mcp): the on-demand award search tool used from Claude. Travel Scout's seats.aero search code started as a copy of it.
- [Travel Tabby](https://github.com/g-dominguez/travel-tabby): the group trip app Scout is moving into.
