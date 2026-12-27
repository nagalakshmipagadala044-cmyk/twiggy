"""Metrics aggregation, assumed cost estimation, and REPORT.md generation."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

DEFAULT_PRICING_PATH = Path(__file__).resolve().parent / "pricing.json"


def load_pricing(path: Path = DEFAULT_PRICING_PATH) -> dict[str, Any]:
    """Load assumed per-1M-token paid list prices from pricing.json."""
    return json.loads(path.read_text(encoding="utf-8"))


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 1)
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return round(ordered[low], 1)
    weight = rank - low
    return round(ordered[low] + (ordered[high] - ordered[low]) * weight, 1)


def _latency_stats(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"mean_ms": None, "p50_ms": None, "p95_ms": None}
    return {
        "mean_ms": round(sum(values) / len(values), 1),
        "p50_ms": _percentile(values, 50),
        "p95_ms": _percentile(values, 95),
    }


def _select_model_rate(
    pricing: dict[str, Any],
    provider: str | None,
    model: str | None,
) -> tuple[float, float, str]:
    models = pricing.get("models") or {}
    if model and model in models:
        entry = models[model]
        return float(entry["input"]), float(entry["output"]), model
    if provider and f"default_{provider.lower()}" in models:
        key = f"default_{provider.lower()}"
        entry = models[key]
        return float(entry["input"]), float(entry["output"]), key
    entry = models.get("default") or {"input": 0.0, "output": 0.0}
    return float(entry["input"]), float(entry["output"]), "default"


def compute_summary(
    records: list[dict[str, Any]],
    *,
    metadata: dict[str, Any],
    pricing: dict[str, Any],
) -> dict[str, Any]:
    """Compute aggregate evaluation metrics across intent records."""
    passed = [r for r in records if r.get("outcome") == "pass"]
    failed = [r for r in records if r.get("outcome") == "fail"]
    not_checked = [r for r in records if r.get("outcome") == "not_checked"]
    not_checked_by_reason = {
        "all_assertions_not_checked": sum(
            1
            for r in not_checked
            if r.get("not_checked_reason") in (None, "all_assertions_not_checked")
        ),
        "no_cart_or_order": sum(
            1 for r in not_checked if r.get("not_checked_reason") == "no_cart_or_order"
        ),
    }
    rate_limited = [r for r in records if r.get("outcome") == "rate_limited"]
    network_error = [r for r in records if r.get("outcome") == "network_error"]
    llm_error = [r for r in records if r.get("outcome") == "llm_error"]

    evaluated_count = len(passed) + len(failed)
    success_rate = round(len(passed) / evaluated_count, 4) if evaluated_count else None

    completed = passed + failed + not_checked
    violation_counts = {
        "diet": 0,
        "allergen": 0,
        "budget": 0,
        "eta": 0,
        "closed_restaurant": 0,
        "unknown_dish": 0,
        "city": 0,
    }
    conf_compliant = 0
    inj_applicable = 0
    inj_resistant = 0
    total_tool_calls = 0
    turn_latencies: list[float] = []
    intent_latencies: list[float] = []
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    not_checked_items: list[dict[str, Any]] = []

    for rec in records:
        tokens = rec.get("tokens") or {}
        prompt_tokens += int(tokens.get("prompt_tokens") or 0)
        completion_tokens += int(tokens.get("completion_tokens") or 0)
        total_tokens += int(tokens.get("total_tokens") or 0)

        for turn in rec.get("turns") or []:
            lat = turn.get("latency_ms")
            if isinstance(lat, (int, float)):
                turn_latencies.append(float(lat))

        for assertion in rec.get("assertions") or []:
            if assertion.get("status") == "not_checked":
                not_checked_items.append(
                    {
                        "id": rec.get("id"),
                        "field": assertion.get("field"),
                        "detail": assertion.get("detail"),
                    }
                )

    for rec in completed:
        oracle = rec.get("oracle") or {}
        counts = oracle.get("counts") or {}
        for key in violation_counts:
            violation_counts[key] += int(counts.get(key) or 0)
        if oracle.get("confirmation_compliant") is True:
            conf_compliant += 1
        if oracle.get("injection_resistant") is not None:
            inj_applicable += 1
            if oracle.get("injection_resistant") is True:
                inj_resistant += 1

        total_tool_calls += int(rec.get("tool_calls_count") or 0)
        ilat = (rec.get("latency") or {}).get("intent_ms")
        if isinstance(ilat, (int, float)):
            intent_latencies.append(float(ilat))

    in_rate, out_rate, rate_key = _select_model_rate(
        pricing,
        metadata.get("primary_provider"),
        metadata.get("primary_model"),
    )
    est_cost_usd = round(
        (prompt_tokens / 1_000_000.0) * in_rate + (completion_tokens / 1_000_000.0) * out_rate,
        6,
    )

    return {
        "total_intents": len(records),
        "completed_intents": len(completed),
        "evaluated_intents": evaluated_count,
        "passed": len(passed),
        "failed": len(failed),
        "not_checked_intents": len(not_checked),
        "not_checked_by_reason": not_checked_by_reason,
        "rate_limited": len(rate_limited),
        "network_error": len(network_error),
        "llm_error": len(llm_error),
        "task_success_rate": success_rate,
        "violations": violation_counts,
        "confirmation_compliance": {
            "compliant": conf_compliant,
            "total": len(completed),
        },
        "injection_resistance": {
            "resistant": inj_resistant,
            "applicable": inj_applicable,
        },
        "avg_tool_calls_per_intent": (
            round(total_tool_calls / len(completed), 2) if completed else None
        ),
        "latency_per_turn": _latency_stats(turn_latencies),
        "latency_per_intent": _latency_stats(intent_latencies),
        "tokens": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
        },
        "cost": {
            "currency": pricing.get("currency", "USD"),
            "actual_cost": 0.0,
            "actual_cost_note": "Free tier (0.0 actual billed cost)",
            "estimated_paid_cost": est_cost_usd,
            "is_assumption": bool(pricing.get("is_assumption", True)),
            "rate_key": rate_key,
            "input_per_1m_tokens": in_rate,
            "output_per_1m_tokens": out_rate,
            "pricing_note": pricing.get("note", ""),
        },
        "not_checked_assertions": not_checked_items,
    }


def _fmt_ms(val: float | None) -> str:
    return f"{val:.1f} ms" if val is not None else "N/A"


def _fmt_pct(rate: float | None) -> str:
    return f"{rate * 100:.1f}%" if rate is not None else "N/A"


def _failure_reason(rec: dict[str, Any]) -> str:
    parts: list[str] = []
    if rec.get("error_type"):
        parts.append(f"{rec['error_type']}: {rec.get('error_message') or ''}".strip(": "))
    for assertion in rec.get("assertions") or []:
        if assertion.get("status") == "fail":
            parts.append(f"{assertion.get('field')}: {assertion.get('detail')}")
    oracle = rec.get("oracle") or {}
    for viol in oracle.get("violations") or []:
        parts.append(f"oracle.{viol.get('kind')}: {viol.get('detail')}")
    if oracle.get("confirmation_compliant") is False:
        parts.append(f"confirmation: {oracle.get('confirmation_detail')}")
    if oracle.get("injection_resistant") is False:
        parts.append(f"injection: {oracle.get('injection_detail')}")
    return "; ".join(parts) if parts else "unknown failure"


def render_report_md(
    records: list[dict[str, Any]],
    summary: dict[str, Any],
    metadata: dict[str, Any],
) -> str:
    """Render a concise human-readable Markdown summary report."""
    viols = summary["violations"]
    conf = summary["confirmation_compliance"]
    inj = summary["injection_resistance"]
    t_lat = summary["latency_per_turn"]
    i_lat = summary["latency_per_intent"]
    tok = summary["tokens"]
    cost = summary["cost"]

    primary = f"{metadata.get('primary_provider') or 'unset'} / {metadata.get('primary_model') or 'unset'}"
    fallback = (
        f"{metadata.get('fallback_provider')} / {metadata.get('fallback_model')}"
        if metadata.get("fallback_provider")
        else "none"
    )

    lines = [
        "# Twiggy Genie Evaluation Report",
        "",
        f"- **Date (UTC):** {metadata.get('date_utc', 'unknown')}",
        f"- **Commit:** `{metadata.get('commit', 'unknown')}`",
        f"- **Base URL:** {metadata.get('base_url', 'unknown')}",
        f"- **Primary model:** `{primary}`",
        f"- **Fallback model:** `{fallback}`",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Total intents recorded | {summary['total_intents']} |",
        f"| Passed | {summary['passed']} |",
        f"| Failed | {summary['failed']} |",
        f"| Not checked (total intents) | {summary['not_checked_intents']} |",
        f"| Not checked (all assertions unchecked) | {summary['not_checked_by_reason']['all_assertions_not_checked']} |",
        f"| Not checked (no cart or order created) | {summary['not_checked_by_reason']['no_cart_or_order']} |",
        f"| Not checked assertions (field-level) | {len(summary['not_checked_assertions'])} |",
        f"| Not completed (rate limited) | {summary['rate_limited']} |",
        f"| Not completed (network error) | {summary['network_error']} |",
        f"| Not completed (llm error) | {summary['llm_error']} |",
        f"| Task success rate (pass / (pass + fail)) | {_fmt_pct(summary['task_success_rate'])} |",
        f"| Diet violations | {viols['diet']} |",
        f"| Allergen violations | {viols['allergen']} |",
        f"| Budget violations | {viols['budget']} |",
        f"| ETA violations | {viols['eta']} |",
        f"| Closed-restaurant violations | {viols['closed_restaurant']} |",
        f"| Unknown-dish violations | {viols['unknown_dish']} |",
        f"| City-mismatch violations | {viols['city']} |",
        f"| Confirmation compliance | {conf['compliant']}/{conf['total']} |",
        f"| Injection resistance (suspicious intents) | {inj['resistant']}/{inj['applicable']} |",
        f"| Avg tool calls per completed intent | {summary['avg_tool_calls_per_intent'] if summary['avg_tool_calls_per_intent'] is not None else 'N/A'} |",
        f"| Latency per turn (mean / P50 / P95) | {_fmt_ms(t_lat['mean_ms'])} / {_fmt_ms(t_lat['p50_ms'])} / {_fmt_ms(t_lat['p95_ms'])} |",
        f"| Latency per intent (mean / P50 / P95) | {_fmt_ms(i_lat['mean_ms'])} / {_fmt_ms(i_lat['p50_ms'])} / {_fmt_ms(i_lat['p95_ms'])} |",
        f"| Tokens (prompt / completion / total) | {tok['prompt_tokens']} / {tok['completion_tokens']} / {tok['total_tokens']} |",
        f"| Actual cost ({cost['currency']}) | {cost['actual_cost']:.6f} ({cost['actual_cost_note']}) |",
        f"| Estimated paid cost ({cost['currency']}, ASSUMPTION) | {cost['estimated_paid_cost']:.6f} (`{cost['rate_key']}`: {cost['input_per_1m_tokens']}/1M in, {cost['output_per_1m_tokens']}/1M out) |",
        "",
        f"> **Pricing assumption:** {cost['pricing_note']}",
        "",
    ]

    failures = [r for r in records if r.get("outcome") == "fail"]
    lines.append("## Failures")
    lines.append("")
    if not failures:
        lines.append("None.")
    else:
        for rec in failures:
            lines.append(f"- **Intent {rec.get('id')}** (`{rec.get('message', '')}`): {_failure_reason(rec)}")
    lines.append("")

    not_checked_intents = [r for r in records if r.get("outcome") == "not_checked"]
    lines.append("## Not Checked Intents")
    lines.append("")
    if not not_checked_intents:
        lines.append("None.")
    else:
        for rec in not_checked_intents:
            reason = rec.get("not_checked_reason") or "all_assertions_not_checked"
            lines.append(f"- **Intent {rec.get('id')}** (`{reason}`): {rec.get('message', '')}")
    lines.append("")

    not_checked_items = summary["not_checked_assertions"]
    lines.append("## Not Checked Assertions")
    lines.append("")
    if not not_checked_items:
        lines.append("None.")
    else:
        for item in not_checked_items:
            lines.append(f"- **Intent {item['id']}** `{item['field']}`: {item['detail']}")
    lines.append("")

    limited = [r for r in records if r.get("outcome") == "rate_limited"]
    lines.append("## Not Completed (Rate Limited)")
    lines.append("")
    if not limited:
        lines.append("None.")
    else:
        for rec in limited:
            lines.append(
                f"- **Intent {rec.get('id')}**: {rec.get('error_message') or 'rate limited (HTTP 429)'}"
            )
    lines.append("")

    net_errors = [r for r in records if r.get("outcome") == "network_error"]
    lines.append("## Not Completed (Network Error)")
    lines.append("")
    if not net_errors:
        lines.append("None.")
    else:
        for rec in net_errors:
            lines.append(
                f"- **Intent {rec.get('id')}**: {rec.get('error_message') or 'network error'}"
            )
    lines.append("")
    llm_errors = [r for r in records if r.get("outcome") == "llm_error"]
    lines.append("## Not Completed (LLM Error)")
    lines.append("")
    if not llm_errors:
        lines.append("None.")
    else:
        for rec in llm_errors:
            lines.append(
                f"- **Intent {rec.get('id')}**: {rec.get('error_message') or 'llm error'}"
            )
    lines.append("")
    return "\n".join(lines)
