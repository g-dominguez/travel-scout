# Standalone, separate from Travel Tabby

The agent is its own repo, not a feature of Travel Tabby. It reuses `award-search-mcp`'s search code for seats.aero, and that MCP server stays the on-demand tool used from Claude.

- **Different stage:** a Travel Tabby Trip needs fixed dates. A Brief starts before the dates, and sometimes the place, are settled.
- **Different risk:** Travel Tabby's ADR 0006 allows one model call with no tools and no agent loop. An agentic workflow shouldn't sit beside the group's money data.
- **Simplicity:** Travel Tabby's ADR 0008 keeps it simple because the group found Wanderlog hard to learn.

Decided in a grilling session on 2026-12-27.

**Revisit when** a Proposal is ready to hand off. The planned link is a Trip Draft in Travel Tabby (Stops and Travel, reviewed before saving), following the Expense Draft pattern.
