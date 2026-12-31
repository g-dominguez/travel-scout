# A tab inside Travel Tabby

The Planner plans trips in Travel Tabby and wants to reach Scout from there, with one sign-in. So Scout's screens (the chat and Proposals) move into Travel Tabby's web app, as a tab only the Conductor sees. Everything that runs stays here, in Scout's own stack: the Lambdas, the table, the schedules, the Bedrock profile, seats.aero and Firecrawl access, and the spend cap. Scout's API trusts Travel Tabby's prod user pool, and Scout's own pool and its hosted login page go away.

This replaces the "own repo, own app" part of ADR 0002. ADR 0002's reasons still hold, and they're why the backend stays apart:

- **Different risk:** Scout is an agent that reads web pages. Travel Tabby's ADR 0006 allows its own API one model call with no tools. Keeping the agent in its own stack, with no access to Travel Tabby's table, keeps that line where it is.
- **Different stage:** a Brief isn't a Trip. It's what the agent is told to look for, which may be flights for a Trip that already exists in Travel Tabby, or for one that doesn't exist yet.

ADR 0001 still holds: Scout is for the Planner alone. Adding a family member is possible on the sign-in side, but seats.aero's terms for a Pro key haven't been checked for it. Check them before anyone else is added.

Decided in a conversation on 2026-12-31.

**Considered options**

- **Scout's own page at `travel-tabby.com/scout/`, opened from a Tabby tab.** It also shares the sign-in and keeps Scout's screens in this repo, but you'd jump out of Tabby's layout and back. Rejected for the feel: Scout should be part of Tabby, not a link out of it.
- **Scout's own page at `scout.travel-tabby.com` (issue #24).** It shares the pool, but tokens are kept per origin, so it's a second sign-in on every device, and the installed app would hand off to the browser.
- **Scout's pool trusting Travel Tabby's pool as a sign-in provider.** Travel Tabby's app client has OAuth turned off, so its pool would need a hosted domain and an OAuth client. Every sign-in would bounce through a redirect, and it gives nothing the shared pool doesn't.
- **Two apps, two sign-ins, a link between them.** Almost no work, but it isn't what was asked for.
- **One repo and one stack.** It puts the agent next to the group's money data, which ADR 0002 ruled out.

**Consequences**

- **Signing in isn't enough.** Travel Tabby's pool holds every Traveler on every Trip. Scout's API checks its own allow-list of emails, kept outside the repo like Travel Tabby's Conductor allow-list and separate from it.
- **Owner IDs change.** A Brief's owner ID is the token's `sub` (`chat_api.py`), and the Planner's `sub` in Travel Tabby's pool is different from the one in Scout's pool. Existing threads and Briefs are re-keyed once when the switch is made.
- **Deploy order.** Scout reads Travel Tabby's pool and app client IDs from SSM, so Travel Tabby deploys first. Travel Tabby's demo pool is never trusted.
- **CORS.** Scout's chat API allows Travel Tabby's origin, not its own CloudFront domain.
- **Sign-in strength changes.** Scout's password and optional authenticator app give way to an email code. Whoever controls the Planner's inbox can use Scout and spend its budget. Accepted at this scale, with the spend cap as the backstop.
- **The token is shared.** The token Scout's API receives also works on Travel Tabby's API. Scout's Lambdas never log or store the `Authorization` header, and it never reaches the model.
- **Scout's screens ship with Travel Tabby.** Changing them means a change and a deploy in Travel Tabby's repo. This repo's `web/` is retired once its screens are ported. Its CloudFront and S3 go with it, and issue #24 mostly goes away.
- **The planned handoff changes.** ADR 0002 planned "Proposal → a new Trip Draft". The first real use is finding flights for a Trip that already exists, so the handoff becomes a Proposal drafted as a Travel Plan (and its Expense) on that Trip, reviewed by the Conductor before saving. Not built yet.

**Revisit when** someone other than the Planner needs Scout (ADR 0001), or Scout's screens change so often that shipping them through Travel Tabby gets in the way.
