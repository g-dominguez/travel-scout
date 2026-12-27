# Deploying Travel Scout to AWS

The stack (`infra/stack.py`, ADR 0003) holds one DynamoDB table and three scheduled Lambdas that call the Engine:

| Job | Lambda handler | Schedule | Reads |
|---|---|---|---|
| Search picks | `travel_scout.handlers.pick_searches` | 00:05 UTC daily | table, Bedrock |
| Searches | `travel_scout.handlers.run_searches` | every 2 minutes | table, seats.aero secret |
| Build Proposals | `travel_scout.handlers.build_proposals` | every hour | table, Bedrock, seats.aero and Firecrawl secrets |

Each Lambda runs one at a time (reserved concurrency 1), so two runs can't spend the same seats.aero calls. Email (issue #13) and the spend cap (issue #12) aren't in the stack yet.

The chat (issue #14, `infra/chat.py`) is in the stack too: a React page served by CloudFront from a private S3 bucket, a Cognito login for the one Planner, and the chat API (API Gateway HTTP API with a JWT authorizer, and one Lambda, `travel_scout.chat_api.handler`, that reads the table and calls Bedrock). The Planner writes and approves Briefs there; the admin command line below still works for the Transfer Partner list and for checking a Brief.

## Prerequisites

1. **AWS credentials** for the target account in your shell (`aws login`, or SSO). Check with `aws sts get-caller-identity`.
2. **A US Region.** The default model is the `us.anthropic.claude-sonnet-5-5` inference profile, which is called from a US Region such as `us-east-1`, `us-east-2` or `us-west-2`. Set `AWS_REGION` (or `CDK_DEFAULT_REGION`) to it.
3. **Bedrock model access.** The account must be able to call the model. If Anthropic models haven't been used in the account before, submit Anthropic's use case form in the Bedrock console first.
4. **Lambda concurrency.** The stack reserves 3 concurrent executions, and Lambda keeps at least 10 unreserved. Check that `aws lambda get-account-settings` shows `ConcurrentExecutions` of at least 13. New accounts sometimes have 10; request an increase in Service Quotas if so.
5. **Tools:** `uv` and Node.js (for `npx aws-cdk@2` and the chat page). No global CDK install is needed.
6. **The chat page, built**, before every `synth`, `diff` or `deploy`: `npm --prefix web ci && npm --prefix web run build`. Synth stops with a message if `web/dist` is missing.
7. **CDK bootstrap**, once per account and Region: `npx aws-cdk@2 bootstrap aws://ACCOUNT/REGION`. This creates resources, so it needs the same approval as a deploy.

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

Optional context, given with `-c key=value` or in `cdk.json`: `modelId`, `plannerEmail`, `appUrl` (default: the chat page's CloudFront URL), `searchEveryMinutes` (default 2), `buildProposalsEveryMinutes` (default 60), `loginDomainPrefix` (default `travel-scout-<account ID>`; the Cognito login domain prefix, which must be unused in the Region), `devUrl` (e.g. `http://localhost:5173`, to sign in from a page run locally; leave empty in normal use).

The deploy prints these outputs; keep them for the steps below:

- `TableName`
- `PickSearchesFunction`, `RunSearchesFunction`, `BuildProposalsFunction`
- `...FunctionLogs`: each job's log group
- `AppUrl`: the chat page (`https://<id>.cloudfront.net`). A Brief's thread is at `AppUrl/briefs/<Brief ID>`, the link alert emails use.
- `UserPoolId`, `UserPoolClientId`, `LoginUrl`: the login
- `ChatApiUrl`, `ChatFunction`, `ChatFunctionLogs`: the chat API and its Lambda

The deploy also writes `config.json` next to the page with the API URL, login URL and app client ID, so the page needs no other configuration. CloudFront can take a few minutes to serve a new deploy everywhere.

## Create the Planner's login

There is no sign-up page: the user pool only takes users made by an administrator. Make the one user from the CLI with your own credentials, using the `UserPoolId` output and the Planner's email:

```sh
aws cognito-idp admin-create-user --user-pool-id <UserPoolId> \
  --username planner@example.com \
  --user-attributes Name=email,Value=planner@example.com Name=email_verified,Value=true \
  --desired-delivery-mediums EMAIL
```

Cognito emails a temporary password (valid 3 days). Open `AppUrl`, sign in with it, and set a password of at least 12 characters with upper and lower case letters and a digit. Marking the email verified is safe here because you typed the address yourself; it lets "Forgot your password?" reach it. Time-based one-time passwords (an authenticator app) can be turned on for the user; SMS isn't set up.

The page keeps the sign-in for the browser tab only and signs in again after an hour, usually without asking while the login session lasts. Sign out from the page's header.

## Write a Brief in the chat

Open `AppUrl` on a phone or a laptop, describe the trip and send. Travel Scout asks about every required value still missing (each Booking Group's Acceptable Cabins and card programs, a Points Limit for each cabin some group accepts, the Cash Limit, dates and airports) and then shows a Brief card of exact values. Nothing runs until you tap Approve on the latest card. To change a Brief later, say what to change in its thread: a new card (a new version) appears, the approved version keeps running until you approve the new one. Each thread shows its share of the 600 daily seats.aero calls.

Each message makes up to two Bedrock calls (reading values, then phrasing questions). API Gateway allows 30 seconds per request; if the model is slow the page shows an error and the message can be sent again. Message text is never logged.

The schedules start as soon as the deploy finishes. With no running Brief, every run does nothing and makes no outside calls.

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

## Pausing and removing

- Pause the schedules without deleting anything: disable the three EventBridge rules in the console, or stop the Briefs with the admin command line.
- `npx aws-cdk@2 destroy TravelScout` removes the Lambdas, rules, roles, the chat API, the page's bucket and its CloudFront distribution. The table and the Cognito user pool are kept (their removal policy is Retain), and so are the secrets, which the stack never owned. The login domain is removed with the stack, so a later deploy makes a new, empty user pool with the same login URL: make the Planner's user again, and delete the old pool by hand.

## Running the chat page locally

`cd web && npm run dev` serves the page at `http://localhost:5173`. Copy `web/config.example.json` to `web/public/config.json` (it's git-ignored) and fill it from the outputs (`ChatApiUrl`, `LoginUrl`, `UserPoolClientId`), and deploy once with `-c devUrl=http://localhost:5173` so the login and the API accept that origin. Remove `devUrl` again afterwards.
