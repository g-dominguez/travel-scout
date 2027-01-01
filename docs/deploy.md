# Deploying Travel Scout to AWS

The stack (`infra/stack.py`, ADR 0003) holds one DynamoDB table and three scheduled Lambdas that call the Engine:

| Job | Lambda handler | Schedule | Reads |
|---|---|---|---|
| Search picks | `travel_scout.handlers.pick_searches` | 00:05 UTC daily | table, Bedrock |
| Searches | `travel_scout.handlers.run_searches` | every 2 minutes | table, seats.aero and Firecrawl secrets |
| Build Proposals | `travel_scout.handlers.build_proposals` | every hour | table, Bedrock, seats.aero and Firecrawl secrets |
| Alerts | `travel_scout.handlers.send_alerts` | every 10 minutes | table, SES (send only, from the sender address) |

Each Lambda runs one at a time (reserved concurrency 1), so two runs can't spend the same seats.aero calls. Each Searches run also makes at most one Cash Brief search on Google Flights through Firecrawl, spread through the UTC day within the daily cash allowance (400 credits, 80 searches); its summary gives each Cash Brief's tries, failures and searches waiting for the allowance. The Alerts job and its SES identity are only in the stack when `plannerEmail` is set (see [Email](#email-alerts-weekly-summaries-and-a-test-email)). The stack also holds the spend cap's AWS Budget (see [Spend cap](#spend-cap)).

The chat API (issue #14, `infra/chat.py`) is in the stack too: an API Gateway HTTP API with a JWT authorizer, and one Lambda, `travel_scout.chat_api.handler`, that reads the table, calls Bedrock, and reads the seats.aero key to recheck an opened Proposal's seats. Its screens are the Scout tab in Travel Tabby's web app, which ships from Travel Tabby's repo (ADR 0005), and the Planner signs in through Travel Tabby (see [Sign in through Travel Tabby](#sign-in-through-travel-tabby)). The Planner writes and approves Briefs there; the admin command line below still works for the Transfer Partner list and for checking a Brief.

## Prerequisites

1. **AWS credentials** for the target account in your shell (`aws login`, or SSO). Check with `aws sts get-caller-identity`.
2. **A US Region.** The default model is the `us.anthropic.claude-sonnet-4-6` inference profile (the newest Claude model this account can call; Claude 5 models returned "not available for this account" on 2026-12-27), which is called from a US Region such as `us-east-1`, `us-east-2` or `us-west-2`. Set `AWS_REGION` (or `CDK_DEFAULT_REGION`) to it.
3. **Bedrock model access.** The account must be able to call the model. If Anthropic models haven't been used in the account before, submit Anthropic's use case form in the Bedrock console first.
4. **Lambda concurrency.** The stack reserves 3 concurrent executions (4 with the Alerts job), and Lambda keeps at least 10 unreserved. Check that `aws lambda get-account-settings` shows `ConcurrentExecutions` of at least 14. New accounts sometimes have 10; request an increase in Service Quotas if so.
5. **Tools:** `uv` and Node.js (for `npx aws-cdk@2`). No global CDK install is needed.
6. **Travel Tabby's prod stage, deployed first, in the same Region.** It writes `/travel-tabby/prod/user-pool-id` and `/travel-tabby/prod/web-client-id` to SSM; the stack reads them when it deploys, and the deploy fails if either is missing.
7. **The Planner allow-list** in SSM, `/travel-scout/planner-emails` (see [Sign in through Travel Tabby](#sign-in-through-travel-tabby)). The deploy fails without it.
8. **CDK bootstrap**, once per account and Region: `npx aws-cdk@2 bootstrap aws://ACCOUNT/REGION`. This creates resources, so it needs the same approval as a deploy.

## Secrets the stack expects

Two Secrets Manager secrets, in the deploy Region, each holding the bare API key as its secret string (not JSON):

| Secret name | Holds |
|---|---|
| `travel-scout/seats-aero-api-key` | the seats.aero Pro API key |
| `travel-scout/firecrawl-api-key` | the Firecrawl API key |

The stack doesn't create them, so the keys never pass through CDK or CloudFormation. Create them in the Secrets Manager console (Other type of secret, Plaintext), or from a file so the key isn't in your shell history:

```sh
aws secretsmanager create-secret --name travel-scout/seats-aero-api-key \
  --secret-string file://path/to/seats-aero-key.txt
```

Delete the file afterwards. To use other names, pass `-c seatsAeroSecretName=...` and `-c firecrawlSecretName=...` to every `cdk` command. The Lambdas get the names as environment variables and read the values at run time; a value is kept in memory for up to 5 minutes and never logged.

## Deploy

From the repo root:

```sh
uv sync
npx aws-cdk@2 synth            # builds the template locally; no AWS changes
npx aws-cdk@2 diff TravelScout # what would change
npx aws-cdk@2 deploy TravelScout
```

Optional context, given with `-c key=value` or in `cdk.json`: `modelId`, `plannerEmail`, `appUrl` (default: `https://travel-tabby.com`, so it rarely needs setting), `searchEveryMinutes` (default 2), `buildProposalsEveryMinutes` (default 60), `senderEmail`, `manageSenderIdentity` (default true), `sendAlertsEveryMinutes` (default 10), and the spend cap settings (`monthlySpendCapUsd`, `firecrawlUsdPerCredit`, `budgetName`). The email settings are explained under [Email](#email-alerts-weekly-summaries-and-a-test-email).

The repo is public, so don't put your email address or app URL in the committed `cdk.json`. Pass them with `-c` on every `cdk` command, or keep them in `~/.cdk.json` (CDK's per-user settings file, outside the repo):

```sh
npx aws-cdk@2 deploy TravelScout -c plannerEmail=you@example.com
```

Without `plannerEmail`, synth warns and the spend cap's budget is deployed with no 80% alarm email.

The deploy prints these outputs; keep them for the steps below:

- `TableName`
- `PickSearchesFunction`, `RunSearchesFunction`, `BuildProposalsFunction`, and `SendAlertsFunction` when `plannerEmail` is set
- `...FunctionLogs`: each job's log group
- `ChatApiUrl`, `ChatFunction`, `ChatFunctionLogs`: the chat API and its Lambda
- `BusyRules`: the names of the busy jobs' rules (see below); the admin command line reads it

### The busy jobs turn themselves on and off

RunSearches, BuildProposals and SendAlerts (the "busy" rules) only run while a Brief is running. Approving a Brief, in the chat or with the admin command line, turns their rules on. The PickSearchesDaily run at 00:05 UTC first ends Briefs past "arrive by", then turns the busy rules off if no Brief is running, or on if one is; its log says which. Ending or pausing a Brief (Booked, Pause, "arrive by" passed) turns nothing off by itself; resuming one turns them on, like approving: the next 00:05 check does. PickSearchesDaily is never turned off.

A deploy that changes one of the busy rules resets it to ENABLED. That's expected and harmless: with no Brief running, the jobs find nothing to do, and the next 00:05 check turns the rule off again.

If turning the rules on fails at approval, the Brief is still approved, the thread's Approved message says searches start after the next daily check, and the Chat log has the error.

## Sign in through Travel Tabby

The chat API's JWT authorizer accepts ID tokens from Travel Tabby's prod pool for its web client, read from the two `/travel-tabby/prod/` SSM parameters at deploy time (never the demo's). Travel Tabby's pool holds every Traveler, so the chat Lambda also checks the token's email: it must be verified and on Scout's own Planner allow-list, or the API answers 403. The list is separate from Travel Tabby's Conductor allow-list.

Make the list once, comma-separated, before the first deploy that needs it:

```sh
aws ssm put-parameter --type String --name /travel-scout/planner-emails \
  --value 'planner@example.com' --region us-east-1
```

The deploy copies it into the chat Lambda's settings, so a change to the list takes effect at the next deploy. ADR 0001 still holds: before adding anyone but the Planner, check seats.aero's terms for a Pro key.

The API allows calls from `https://travel-tabby.com` only. The token it receives also works on Travel Tabby's API, so the chat Lambda never logs or stores the `Authorization` header and never passes it to the model.

### Move existing threads and Briefs to the new owner ID

A thread's and a Brief's owner ID is the token's `sub`, and the Planner's `sub` in Travel Tabby's pool differed from the one in Scout's old pool. They were moved once, on 2027-01-01, right after the deploy that switched the sign-in. The command stays for moving them again, for example to another pool, with your own credentials. OLD_ID is the owner ID on the existing records.

```sh
# The new ID: the Planner's sub in Travel Tabby's prod pool.
aws cognito-idp list-users --user-pool-id "$(aws ssm get-parameter --name /travel-tabby/prod/user-pool-id --query Parameter.Value --output text)" \
  --filter 'email = "planner@example.com"' --query 'Users[].Attributes[?Name==`sub`].Value'

uv run python -m travel_scout.admin --table <TableName> rekey-owner OLD_ID NEW_ID          # dry run: counts only
uv run python -m travel_scout.admin --table <TableName> rekey-owner OLD_ID NEW_ID --write  # moves them
```

It moves every thread, Brief and Cash Brief (every version) with the old ID and leaves any other owner's alone. It prints counts only. Running it again moves nothing. Each record is read and written whole, so run it when no job is writing, not in the minutes after an approval, a Booked, a Pause or a Resume.

### Remove Scout's old pool (once, after the issue #80 deploy)

Scout had its own user pool until issue #80. The deploy that removed it from the stack deleted its login domain and app client, but kept the pool itself (its removal policy was Retain). Delete it by hand once the Scout tab still works after that deploy:

```sh
aws cognito-idp list-user-pools --max-results 60 --query "UserPools[?Name=='travel-scout-planner']"
aws cognito-idp delete-user-pool --user-pool-id <the pool's ID>
```

## Write a Brief in the chat

Open the Scout tab in Travel Tabby on a phone or a laptop, describe the trip and send. A Stretch is read as the most a limit may bend to: "60k-70k a seat" is a Points Limit of 60,000 with a Stretch up to 70,000, and the card shows it that way. A top below its limit is left out, with a note saying so. Travel Scout asks about every required value still missing (each Booking Group's Acceptable Cabins and card programs, a Points Limit for each cabin some group accepts, the Cash Limit, dates and airports) and then shows a Brief card of exact values. Nothing runs until you tap Approve on the latest card. To change a Brief later, say what to change in its thread: a new card (a new version) appears, the approved version keeps running until you approve the new one. Each thread shows its share of the 600 daily seats.aero calls.

Each message makes up to two Bedrock calls (reading values, then phrasing questions). API Gateway allows 30 seconds per request; if the model is slow the tab shows an error and the message can be sent again. Message text is never logged.

### Proposals, Stretch questions, Booked, Pause and Resume

A running Brief's thread lists its current Proposals, best first, with every detail: flights, each Booking Group's cabin, program, points per seat and transfer, labels, cash lines, seats left, booking links and the "copy for the group" text (Positioning included), with a Copy button.

- **Opening a Proposal** rechecks its seats with one seats.aero call for that route and day, counted against the Brief's share and recorded in the search record like any search. It doesn't when the share is used up, the Brief has ended, or the same recheck ran in the last 10 minutes; the Proposal then shows the seats last seen and says why. A failed call says so too.
- **Stretch questions.** When a build of Proposals leaves a Brief with none, and some found flight would make one if a single cabin's Points Limit bent past its Stretch, Travel Scout asks in the thread to go up to the fewest points per seat that would do it. The alerts job emails the question with a link (`{appUrl}/?scout=<briefId>#stretch-<n>`), once. Searching carries on within the current limits meanwhile. Only one question waits at a time. **Yes** runs a new version at once with that cabin's Stretch raised (Proposals past the Points Limit are labeled stretched); **No** changes nothing, and that cabin isn't asked about again at that many points or more. The Cash Limit only flags and "arrive by" isn't searched past, so only Points Limits are asked about. Briefs added with the admin command have no thread and are never asked.
- **Booked** ends the Brief for good: no more searches, Proposals or alerts.
- **Pause** (`POST /briefs/{briefId}/pause`, or `/stop`, its old name, until Travel Tabby switches its button) turns the Brief off until it is resumed: no searches, Proposals, alerts, summaries or Stretch question emails, and no share of the daily calls or the cash allowance. The chat stays open, but Stretch questions wait for a Resume. "Arrive by" passing still ends a paused Brief at the 00:05 check.
- **Resume** (`POST /briefs/{briefId}/resume`), or approving a new version while paused, turns it back on and the busy jobs with it. It's refused, with the reason in the thread, once "arrive by" has passed or when a Cash Brief's searches don't fit the daily cash allowance. The next weekly summary is a week after the resume. Briefs stopped before #87 are paused and can be resumed.

The schedules start as soon as the deploy finishes. With no running Brief, every run does nothing and makes no outside calls.

## Spend cap

Bedrock, AWS and Firecrawl together are capped per calendar month (UTC). At the cap, the search picks and Build Proposals jobs skip their work (no Bedrock or Firecrawl calls) and searches keep running. Each job's summary then carries a warning saying so.

- **The budget.** The stack creates an AWS Budget (`AWS::Budgets::Budget`, default name `travel-scout-monthly-cap`): a monthly cost budget for the cap, counting usage before credits and refunds, that emails `plannerEmail` when actual spend passes 80%. It covers the whole account, so anything else in the account counts too. Budgets without actions are free.
- **Scout's share.** To see how much of the account's spend is Scout's, group Cost Explorer by the `Project` tag (`travel-scout`). The stack tags every resource it makes. Bedrock calls go through `ModelProfile`, an application inference profile the stack makes for the configured `modelId` and tags too; the Lambdas get its ARN as their model ID. A system-defined profile (the `us.` IDs) can't be tagged, so calls made with it directly wouldn't show as Scout's. CDK's own deploy-time helper Lambdas can't be tagged; they cost a fraction of a cent.
- **The tag must be activated once.** Cost Explorer shows a tag only after it's activated as a cost allocation tag, which is an account setting outside the stack (see below). The budget and the switch don't use it.
- **What the switch counts.** The search picks and Build Proposals Lambdas read the budget's month-to-date actual spend (`DescribeBudget`, reused for 10 minutes) and add the Firecrawl credits spent this month at `firecrawlUsdPerCredit`. Credits are kept on the table (item `SPEND` / `FIRECRAWL_CREDITS#YYYY-MM`) as each Firecrawl call reports them, failed calls included: the month's total in `credits`, and each UTC day's count per use in fields like `positioning#2027-02-14` and `cash#2027-02-14`, all changed in one update. Each job's summary (`<job> finished: {...}`) gives the credits that run spent, by use. Cost Explorer isn't used: its API costs $0.01 a request.
- **Lag.** AWS refreshes a budget's spend a few times a day, so both the switch and the 80% email trail real spend by hours.
- **Firecrawl isn't in the 80% email.** AWS Budgets can only see AWS costs, so the email fires at 80% of AWS spend alone. The switch at 100% does count Firecrawl.
- **If the spend can't be read** (budget missing, permission denied), the switch treats the cap as reached: picks and Proposal building pause, searches keep running, and the job summary says why.

| Context key | Default | Meaning |
|---|---|---|
| `monthlySpendCapUsd` | `25` | The cap, in USD. Sets the budget amount and the switch. |
| `firecrawlUsdPerCredit` | `0.01` (**placeholder**) | Firecrawl's dollar price per credit. A Stage 0 open item (PLAN.md): set the real price once known. The placeholder is meant to be on the high side. |
| `budgetName` | `travel-scout-monthly-cap` | The budget's name. Must be unique in the account. |

The two jobs' roles get `budgets:ViewBudget` on that budget and `aws-portal:ViewBilling` (which the Service Authorization Reference lists for `DescribeBudget`; it takes no resource). Build Proposals also gets `dynamodb:UpdateItem` on the table to add credits.

**Activate the cost tag (once per account).** Up to 24 hours after the first deploy with the tag, the key appears in Billing. Then:

```sh
aws ce list-cost-allocation-tags --tag-keys Project --region us-east-1   # Status: Inactive
aws ce update-cost-allocation-tags-status --cost-allocation-tags-status TagKey=Project,Status=Active --region us-east-1
```

Cost Explorer picks it up at its next refresh, up to another 24 hours. Charges made before activation aren't tagged unless you backfill (`aws ce start-cost-allocation-tag-backfill --backfill-from YYYY-MM-01T00:00:00Z`).

To check after a deploy: `aws budgets describe-budget --account-id ACCOUNT --budget-name travel-scout-monthly-cap --region us-east-1` shows the limit, and `describe-notifications-for-budget` the 80% alarm.

## Add the Transfer Partner list and a Brief

Write both as JSON in the shape of `docs/examples/transfer-partners.example.json` and `docs/examples/brief.example.json`. Keep the real files outside the repo: the repo is public and the Brief names real Travelers.

```sh
TABLE=<TableName output>
uv run python -m travel_scout.admin --table $TABLE keep-transfer-partners ~/travel-scout/transfer-partners.json
uv run python -m travel_scout.admin --table $TABLE add-brief ~/travel-scout/brief.json
```

`add-brief` stores the Brief as version 1 and approves it, printing its ID, or lists the reasons it can't be approved. It turns the busy jobs on using the stack's `BusyRules` output (`--stack`, default `TravelScout`), so your credentials need `cloudformation:DescribeStacks` and `events:EnableRule`; if that fails, it says searches start after the next daily check at 00:05 UTC. From then on the scheduled searches spend its share of the 600 daily seats.aero calls. To pause it: `... pause BRIEF_ID`; to turn it back on: `... resume BRIEF_ID` (turns the busy jobs on, like `add-brief`).

## Check one run: search picks, then searches, then Proposals

Run each job once by hand, in order, and check it before the next. `aws lambda invoke` waits for the run and writes the job's summary to the output file. Summaries hold counts and warnings, never a secret.

1. **Search picks** (calls Bedrock once per running Brief):

   ```sh
   aws lambda invoke --function-name <PickSearchesFunction> --cli-binary-format raw-in-base64-out --payload '{}' /tmp/picks.json
   cat /tmp/picks.json
   ```

   Expect `"picked": N` with N above 0 for the Brief. `"picked": 0` with the note means the model call failed or every pick was refused; read the log group. The model replies with at most 12 picks, each some origin airports, some destination airports and up to 6 date ranges; code turns each into searches of one seats.aero call each, covering up to 25 airport pairs. "Model reply cut off at the token cap" in the log means the reply reached `maxTokens`: nothing is picked that run and the Brief searches its own route.

2. **Searches** (at most one seats.aero call per running Brief per run, and none for a Brief whose every search got an answer in the last 6 hours):

   ```sh
   aws lambda invoke --function-name <RunSearchesFunction> --cli-binary-format raw-in-base64-out --payload '{}' /tmp/search.json
   cat /tmp/search.json
   uv run python -m travel_scout.admin --table $TABLE show BRIEF_ID
   ```

   Expect `calls_today` to have gone up (unless the same searches already ran within 6 hours), and `show` to list the search with outcome `seats`, `no seats` or `failed`. A search over several airports shows them joined by `/`, e.g. `CDG/NCE to JFK/LAX`. `failed` means the call didn't work (a bad key or an outage), never "no seats". A warning that seats.aero had more results than one call returns means later results were left out; it should be rare.

3. **Build Proposals** (Bedrock to choose Positioning, Firecrawl for prices):

   ```sh
   aws lambda invoke --function-name <BuildProposalsFunction> --cli-binary-format raw-in-base64-out --payload '{}' /tmp/proposals.json
   cat /tmp/proposals.json
   uv run python -m travel_scout.admin --table $TABLE show BRIEF_ID
   ```

   Expect a `proposals` count for the Brief and no warning about the Transfer Partner list. Zero Proposals can be right if the seats found don't fit the Brief.

If a run fails, `"FunctionError"` appears in the invoke output. Read the log:

```sh
aws logs tail <...FunctionLogs output> --since 15m
```

A missing or unreadable secret fails the run with `Couldn't read secret <name> (<error code>)`. Bedrock refusals show as the model call failing, with its error code.

## Email: alerts, weekly summaries and a test email

The Alerts job runs `Engine.send_alerts()` every 10 minutes: an email as soon as a Proposal is new (or worth a repeat), and each running Brief's weekly summary when it's due. Every alert and summary links to `{appUrl}/?scout=<briefId>`, which opens the Brief in Travel Tabby's Scout tab, and each "+N more" and pick links to `…&day=<YYYY-MM-DD>&hub=<city>` for that day and hub on its Proposals tab. Travel Tabby reads these addresses from travel-tabby#138; until that's deployed they land on its home page. The test email links to `{appUrl}/`. Email goes out through Amazon SES, plain text, from the sender address to `plannerEmail`.

### Settings

| Context key | What it is |
|---|---|
| `plannerEmail` | Where alerts go. Without it the stack has no Alerts job and no SES identity, and `synth` warns. |
| `appUrl` | Where each email's link goes. Defaults to `https://travel-tabby.com`; set it only for another address. |
| `senderEmail` | The From address. Empty (the default) means the Planner's own address. |
| `manageSenderIdentity` | `true` (default): the stack creates the sender's SES email identity. `false`: you verified it (or its domain) in SES yourself. |
| `sendAlertsEveryMinutes` | How often the Alerts job runs (default 10). A new Proposal is emailed within this long of being built. |

The Alerts job's role can call only `ses:SendEmail` (SES API v2), and only with the sender as the From address. It reads no secret and can't call the model.

### Verify the sender (manual, once)

SES only sends from a verified address, and the stack can't click the link for you.

1. When the deploy creates the sender identity, SES emails a verification link to the sender address. Open it within 24 hours. (If the identity already exists in SES in this Region, the deploy fails with "already exists": deploy with `-c manageSenderIdentity=false` instead.)
2. Check it's verified (read-only):

   ```sh
   aws sesv2 get-email-identity --email-identity SENDER_ADDRESS
   ```

   Expect `"VerifiedForSendingStatus": true`. If the link expired, open the identity in the SES console and send the verification email again.

### The SES sandbox

New SES accounts are in the sandbox in each Region: email can only go **to** (1) an address verified as its own SES identity, (2) the SES mailbox simulator, or (3) any address at a domain verified in the account. The limit is on the recipient; verifying the sender doesn't lift it.

- With the default (sender = `plannerEmail`), one verified address covers both ends, so alerts work in the sandbox. This is the expected setup for one Planner.
- With a different `senderEmail`, also verify the Planner's address as an SES identity in the same Region (SES console, Identities, Create identity, Email address), or request production access in the SES console (Account dashboard). Production access is reviewed by AWS and isn't needed for Travel Scout's one recipient.

Deliverability: mail From an address at a big webmail provider, sent through SES, is checked against that provider's DMARC policy. If the sender's domain publishes `p=quarantine` or `p=reject` (check with `dig TXT _dmarc.DOMAIN`), alerts can land in spam or bounce. In that case use a `senderEmail` at a domain you control, verify the domain in SES with DKIM, and deploy with `-c manageSenderIdentity=false`.

### Send one test email

After the sender is verified, run the Alerts job once with the test payload. It sends one email to the Planner and nothing else (no alerts, no history saved):

```sh
aws lambda invoke --function-name <SendAlertsFunction> --cli-binary-format raw-in-base64-out \
  --payload '{"test_email": true}' /tmp/test-email.json
cat /tmp/test-email.json
```

Expect `"test_email": "sent to the Planner"` and an email titled "Travel Scout test email" in the Planner's inbox (check spam). A `FunctionError` with `MessageRejected` means the sender (or, in the sandbox, the recipient) isn't verified in this Region; `AccessDenied` on `ses:SendEmail` means the From address doesn't match `senderEmail`. Read the log with `aws logs tail <SendAlertsFunctionLogs output> --since 15m`; it holds the SES error code and the subject, never the body.

To check the scheduled path too, invoke it with `--payload '{}'`: the result lists each running Brief with the number of `emails` sent this run (usually 0).

## Pausing and removing

- Pause the schedules without deleting anything: pause the Briefs (in the chat or with the admin command line); the 00:05 UTC check then turns the busy rules off. Disabling a rule by hand in the console works too, but approving a Brief or the 00:05 check turns the busy rules back on while a Brief is running.
- `npx aws-cdk@2 destroy TravelScout` removes the Lambdas, rules, roles, the SES sender identity (when the stack created it) and the chat API. The table is kept (its removal policy is Retain), and so are the secrets, which the stack never owned.
