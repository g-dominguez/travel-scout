# AWS, with Travel Tabby's stack

v1 has a chat screen, used from a phone as well as a laptop, and searches that run on a schedule, so it needs a hosted backend and a login either way. It runs on AWS with the stack Travel Tabby already uses: React, Python on Lambda, DynamoDB, Claude on Bedrock, and AWS CDK, with a login for a single user. The rejected alternative was a page that runs only on the laptop, with GitHub Actions doing the searches. It's cheaper and simpler, but unusable away from the laptop. Reusing one stack also means one set of patterns to learn and explain.

Decided in a grilling session on 2026-12-27.

**Revisit when** AWS cost for a single user is clearly out of line with the value, or the agent loop needs something Lambda can't run within its time limit.
