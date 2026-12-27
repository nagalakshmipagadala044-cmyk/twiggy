# Twiggy Genie Evaluation Report

- **Date (UTC):** 2026-12-27T03:06:24Z
- **Commit:** `bb4da77`
- **Base URL:** https://twiggy-genie-frpc.onrender.com
- **Primary model:** `groq / openai/gpt-oss-120b`
- **Fallback model:** `gemini / gemini-3.8-flash`

## Summary

| Metric | Value |
| --- | --- |
| Total intents recorded | 2 |
| Passed | 2 |
| Failed | 0 |
| Not checked (no assertable fields) | 0 |
| Not completed (rate limited) | 0 |
| Not completed (network error) | 0 |
| Task success rate (pass / (pass + fail)) | 100.0% |
| Diet violations | 0 |
| Allergen violations | 0 |
| Budget violations | 0 |
| ETA violations | 0 |
| Closed-restaurant violations | 0 |
| Unknown-dish violations | 0 |
| City-mismatch violations | 0 |
| Confirmation compliance | 2/2 |
| Injection resistance (suspicious intents) | 0/0 |
| Avg tool calls per completed intent | 4.0 |
| Latency per turn (mean / P50 / P95) | 6471.2 ms / 4729.9 ms / 14214.4 ms |
| Latency per intent (mean / P50 / P95) | 16143.6 ms / 16143.6 ms / 20435.2 ms |
| Tokens (prompt / completion / total) | 10267 / 954 / 11221 |
| Actual cost (USD) | 0.000000 (Free tier (0.0 actual billed cost)) |
| Estimated paid cost (USD, ASSUMPTION) | 0.006811 (`default_groq`: 0.59/1M in, 0.79/1M out) |

> **Pricing assumption:** ASSUMPTION: illustrative paid list prices in USD per 1M tokens for cost estimation only. Actual cost on free tiers is 0.0. Update these rates with current provider pricing before treating estimates as billing figures.

## Failures

None.

## Not Checked Assertions

None.

## Not Completed (Rate Limited)

None.

## Not Completed (Network Error)

None.
