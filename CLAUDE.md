# Travel Scout

See `PROJECT_SUMMARY.md` for the agreed v1 design, `GLOSSARY.md` for domain language, `docs/adr/` for recorded decisions, and `PLAN.md` for Stage 0 setup.

## Testing approach

Logic with rules you can state up front (Brief limits, building Proposals, dropping Proposals beaten on both points and cash, repeat alerts, the call budget) is built test-first with the `tdd` skill. Infrastructure and configuration are built first, then tested, and the deploy is verified.

## Project notes

- The seats.aero API key and other secrets come from environment variables or AWS. Never print them, commit them or return them from a tool.
- The repo is public. seats.aero's terms don't allow publishing their availability data, so test fixtures use made-up data.
- Tests must not hit the network or send email.
- Don't commit or push unless asked.
