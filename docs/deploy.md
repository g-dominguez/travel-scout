# Deploying Travel Scout to AWS

The stack (`infra/stack.py`, ADR 0003) holds one DynamoDB table and three scheduled Lambdas that call the Engine:

| Job | Lambda handler | Schedule | Reads |
|---|---|---|---|
| Search picks | `travel_scout.handlers.pick_searches` | 00:05 UTC daily | table, Bedrock |
| Searches | `travel_scout.handlers.run_searches` | every 2 minutes | table, seats.aero secret |
| Build Proposals | `travel_scout.handlers.build_proposals` | every hour | table, Bedrock, seats.aero and Firecrawl secrets |
| Alerts | `travel_scout.handlers.send_alerts` | every 10 minutes | table, SES (send only, from the sender address) |

Each Lambda runs one at a time (reserved concurrency 1), so two runs can't spend the same seats.aero calls. The Alerts job and its SES identity are only in the stack when `plannerEmail` is set (see [Email](#email-alerts-weekly-summaries-and-a-test-email)). The stack also holds the spend cap's AWS Budget (see [Spend cap](#spend-cap)). The chat (issue #14) isn't in the stack yet. Until the chat exists, Briefs are added with the admin command line below.

## Prerequisites

1. **AWS credentials** for the target account in your shell (`aws login`, or SSO). Check with `aws sts get-caller-identity`.
2. **A US Region.** The default model is the `us.anthropic.claude-sonnet-5-5` inference profile, which is called from a US Region such as `us-east-1`, `us-east-2` or `us-west-2`. Set `AWS_REGION` (or `CDK_DEFAULT_REGION`) to it.
3. **Bedrock model access.** The account must be able to call the model. If Anthropic models haven't been used in the account before, submit Anthropic's use case form in the Bedrock console first.
4. **Lambda concurrency.** The stack reserves 3 concurrent executions (4 with the Alerts job), and Lambda keeps at least 10 unreserved. Check that `aws lambda get-account-settings` shows `ConcurrentExecutions` of at least 14. New accounts sometimes have 10; request an increase in Service Quotas if so.
5. **Tools:** `uv` and Node.js (for `npx aws-cdk@2`). No global CDK install is needed.
6. **CDK bootstrap**, once per account and Region: `npx aws-cdk@2 bootstrap aws://ACCOUNT/REGION`. This creates resources, so it needs the same approval as a deploy.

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

Optional context, given with `-c key=value` or in `cdk.json`: `modelId`, `plannerEmail`, `appUrl`, `searchEveryMinutes` (default 2), `buildProposalsEveryMinutes` (default 60), `senderEmail`, `manageSenderIdentity` (default true), `sendAlertsEveryMinutes` (default 10), and the spend cap settings (`monthlySpendCapUsd`, `firecrawlUsdPerCredit`, `budgetName`). The email settings are explained under [Email](#email-alerts-weekly-summaries-and-a-test-email).

The repo is public, so don't put your email address or app URL in the committed `cdk.json`. Pass them with `-c` on every `cdk` command, or keep them in `~/.cdk.json` (CDK's per-user settings file, outside the repo):

```sh
npx aws-cdk@2 deploy TravelScout -c plannerEmail=you@example.com -c appUrl=https://...
```

Without `plannerEmail`, synth warns and the spend cap's budget is deployed with no 80% alarm email.

The deploy prints these outputs; keep them for the steps below:

- `TableName`
- `PickSearchesFunction`, `RunSearchesFunction`, `BuildProposalsFunction`, and `SendAlertsFunction` when `plannerEmail` is set
- `...FunctionLogs`: each job's log group

The schedules start as soon as the deploy finishes. With no running Brief, every run does nothing and makes no outside calls.

## Spend cap

Bedrock, AWS and Firecrawl together are capped per calendar month (UTC). At the cap, the search picks and Build Proposals jobs skip their work (no Bedrock or Firecrawl calls) and searches keep running. Each job's summary then carries a warning saying so.

- **The budget.** The stack creates an AWS Budget (`AWS::Budgets::Budget`, default name `travel-scout-monthly-cap`): a monthly cost budget for the cap, counting usage before credits and refunds, that emails `plannerEmail` when actual spend passes 80%. It covers the whole account, so anything else in the account counts too. Budgets without actions are free.
- **What the switch counts.** The search picks and Build Proposals Lambdas read the budget's month-to-date actual spend (`DescribeBudget`, reused for 10 minutes) and add the Firecrawl credits spent this month at `firecrawlUsdPerCredit`. Credits are kept on the table (item `SPEND` / `FIRECRAWL_CREDITS#YYYY-MM`) as each Firecrawl call reports them. Cost Explorer isn't used: its API costs $0.01 a request.
- **Lag.** AWS refreshes a budget's spend a few times a day, so both the switch and the 80% email trail real spend by hours.
- **Firecrawl isn't in the 80% email.** AWS Budgets can only see AWS costs, so the email fires at 80% of AWS spend alone. The switch at 100% does count Firecrawl.
- **If the spend can't be read** (budget missing, permission denied), the switch treats the cap as reached: picks and Proposal building pause, searches keep running, and the job summary says why.

| Context key | Default | Meaning |
|---|---|---|
| `monthlySpendCapUsd` | `25` | The cap, in USD. Sets the budget amount and the switch. |
| `firecrawlUsdPerCredit` | `0.01` (**placeholder**) | Firecrawl's dollar price per credit. A Stage 0 open item (PLAN.md): set the real price once known. The placeholder is meant to be on the high side. |
| `budgetName` | `travel-scout-monthly-cap` | The budget's name. Must be unique in the account. |

The two jobs' roles get `budgets:ViewBudget` on that budget and `aws-portal:ViewBilling` (which the Service Authorization Reference lists for `DescribeBudget`; it takes no resource). Build Proposals also gets `dynamodb:UpdateItem` on the table to add credits.

To check after a deploy: `aws budgets describe-budget --account-id ACCOUNT --budget-name travel-scout-monthly-cap --region us-east-1` shows the limit, and `describe-notifications-for-budget` the 80% alarm.

## Add the Transfer Partner list and a Brief

Write both as JSON in the shape of `docs/examples/transfer-partners.example.json` and `docs/examples/brief.example.json`. Keep the real files outside the repo: the repo is public and the Brief names real Travelers.

```sh
TABLE=<TableName output>
uv run python -m travel_scout.admin --table $TABLE keep-transfer-partners ~/travel-scout/transfer-partners.json
uv run python -m travel_scout.admin --table $TABLE add-brief ~/travel-scout/brief.json
```

`add-brief` stores the Brief as version 1 and approves it, printing its ID, or lists the reasons it can't be approved. From then on the scheduled searches spend its share of the 600 daily seats.aero calls. To stop it: `... stop BRIEF_ID`.

## Check one run: search picks, then searches, then Proposals

Run each job once by hand, in order, and check it before the next. `aws lambda invoke` waits for the run and writes the job's summary to the output file. Summaries hold counts and warnings, never a secret.

1. **Search picks** (calls Bedrock once per running Brief):

   ```sh
   aws lambda invoke --function-name <PickSearchesFunction> --cli-binary-format raw-in-base64-out --payload '{}' /tmp/picks.json
   cat /tmp/picks.json
   ```

   Expect `"picked": N` with N above 0 for the Brief. `"picked": 0` with the note means the model call failed or every pick was refused; read the log group.

2. **Searches** (one seats.aero call per running Brief per run):

   ```sh
   aws lambda invoke --function-name <RunSearchesFunction> --cli-binary-format raw-in-base64-out --payload '{}' /tmp/search.json
   cat /tmp/search.json
   uv run python -m travel_scout.admin --table $TABLE show BRIEF_ID
   ```

   Expect `calls_today` to have gone up, and `show` to list the search with outcome `seats`, `no seats` or `failed`. `failed` means the call didn't work (a bad key or an outage), never "no seats".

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

The Alerts job runs `Engine.send_alerts()` every 10 minutes: an email as soon as a Proposal is new (or worth a repeat), and each running Brief's weekly summary when it's due. Every email links to the Brief's thread at `{appUrl}/briefs/{brief_id}`. Email goes out through Amazon SES, plain text, from the sender address to `plannerEmail`.

### Settings

| Context key | What it is |
|---|---|
| `plannerEmail` | Where alerts go. Without it the stack has no Alerts job and no SES identity, and `synth` warns. |
| `appUrl` | The chat's base URL, used in each email's link. Without it the link is relative, and `synth` warns. |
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

- Pause the schedules without deleting anything: disable the EventBridge rules in the console, or stop the Briefs with the admin command line.
- `npx aws-cdk@2 destroy TravelScout` removes the Lambdas, rules, roles and the SES sender identity (when the stack created it). The table is kept (its removal policy is Retain), and so are the secrets, which the stack never owned.
