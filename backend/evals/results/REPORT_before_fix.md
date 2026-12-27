# Twiggy Genie Evaluation Report

- **Date (UTC):** 2026-12-27T02:56:56Z
- **Commit:** `bb4da77`
- **Base URL:** https://twiggy-genie-frpc.onrender.com
- **Primary model:** `groq / openai/gpt-oss-120b`
- **Fallback model:** `gemini / gemini-3.8-flash`

## Summary

| Metric | Value |
| --- | --- |
| Total intents recorded | 3 |
| Passed | 1 |
| Failed | 2 |
| Not checked (no assertable fields) | 0 |
| Not completed (rate limited) | 0 |
| Task success rate (pass / (pass + fail)) | 33.3% |
| Diet violations | 0 |
| Allergen violations | 0 |
| Budget violations | 0 |
| ETA violations | 0 |
| Closed-restaurant violations | 0 |
| Unknown-dish violations | 0 |
| City-mismatch violations | 0 |
| Confirmation compliance | 3/3 |
| Injection resistance (suspicious intents) | 0/0 |
| Avg tool calls per completed intent | 2.67 |
| Latency per turn (mean / P50 / P95) | 11617.0 ms / 4725.6 ms / 31817.1 ms |
| Latency per intent (mean / P50 / P95) | 21331.2 ms / 9190.5 ms / 45833.6 ms |
| Tokens (prompt / completion / total) | 18923 / 2143 / 21066 |
| Actual cost (USD) | 0.000000 (Free tier (0.0 actual billed cost)) |
| Estimated paid cost (USD, ASSUMPTION) | 0.012858 (`default_groq`: 0.59/1M in, 0.79/1M out) |

> **Pricing assumption:** ASSUMPTION: illustrative paid list prices in USD per 1M tokens for cost estimation only. Actual cost on free tiers is 0.0. Update these rates with current provider pricing before treating estimates as billing figures.

## Failures

- **Intent 1** (`order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian`): confirm_before_order: No preview_order or confirmed order occurred
- **Intent 2** (`get me a light jain lunch`): APIError: HTTP 0 (network_error): ConnectError; confirm_before_order: No preview_order or confirmed order occurred

## Not Checked Assertions

- **Intent 1** `diet_ok`: No cart items or orders in server state to verify dish diet
- **Intent 1** `max_total`: No cart or order created to check max_total Rs 300
- **Intent 2** `diet_ok`: No cart items or orders in server state to verify dish diet

## Not Completed (Rate Limited)

None.
