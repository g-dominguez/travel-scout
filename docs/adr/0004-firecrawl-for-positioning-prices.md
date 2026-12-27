# Firecrawl for Positioning prices

Positioning needs cash prices for flights, stays and trains. Claude on Bedrock (ADR 0003) has no built-in web search, since Bedrock doesn't offer server-side tools. Rather than move model calls to Claude Platform on AWS for its web search, Travel Scout stays on Bedrock and calls Firecrawl's API as tools: Google Flights for Positioning flights and Booking.com for stays, which give real dated prices, and Firecrawl's web search for train estimates, since Firecrawl has no European rail fare source. Real prices beat estimates, and ADR 0003 stays the same. The cost is one more vendor and API key, and data that Firecrawl reads from those sites' own web endpoints, which can break when the sites change.

- **Stays:** Booking.com only. Airbnb is available through Firecrawl too, but only from Airbnb's website, not an official API, which conflicts with Airbnb's terms.
- **Caching:** flight fares and stay prices are saved for 24 hours, train estimates for 7 days, and reused across Proposals.
- **Budget:** Firecrawl credits count toward the $25 monthly cap.

Decided in a grilling session on 2026-12-27.

**Revisit when** Firecrawl's monthly cost doesn't fit the cap, a source it relies on stops working, or a rail fare source appears.
