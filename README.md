# twiggy
AI-native food ordering: a FastAPI commerce backend, a remote MCP server, and Genie, a LangGraph agent, with code-enforced diet, allergen, budget and confirmation guardrails.
# Twiggy Genie

Order food through any MCP-capable AI assistant, or through Genie, Twiggy's
own web agent. Both use the same backend, the same eight MCP tools and the
same safety rules.

> "Order something spicy under ₹300 that arrives in 30 minutes, no peanuts,
> I'm vegetarian."

## What it does

- **Commerce backend:** restaurant search with diet, allergen, price, rating
  and delivery-time filters; carts; orders with a simulated lifecycle
  (PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED).
- **MCP server:** eight typed tools at `/mcp` over Streamable HTTP with
  per-user bearer auth.
- **Genie agent:** multi-turn ordering with a visible tool-call trace, a
  live cart, and a cart preview before every order.
- **Guardrails in code:** allergen and diet checks, budget limits,
  above-₹2,000 acknowledgement, and single-use confirmation IDs. These are
  enforced by the service layer, not by prompts.
- **Evaluation:** a reproducible script that runs sample intents end to end.

## Design principle

The model proposes; the service layer decides.

## Status

Work in progress. Features are listed here only after they work.
