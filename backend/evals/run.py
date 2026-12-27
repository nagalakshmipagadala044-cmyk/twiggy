"""CLI evaluation runner for Twiggy Genie.

Runs the real Genie agent over live Streamable HTTP MCP against an eval user,
verifies outcomes deterministically via REST state and an independent raw
dataset oracle, saves results after every intent, and tracks HTTP 429 /
RateLimited separately from task passes and failures.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.agent.core import AgentState, TurnResult, run_turn
from app.agent.llm import AgentConfigError, LLMError, RateLimited
from app.agent.safety import HIGH_VALUE_THRESHOLD_PAISE
from app.config import Settings, get_settings
from evals.assertions import evaluate_assertions
from evals.client import (
    DEFAULT_HEALTHZ_POLL_SECONDS,
    DEFAULT_HEALTHZ_TIMEOUT_SECONDS,
    EvalAPIClientProtocol,
    EvalAPIError,
    EvalNetworkError,
    HTTPEvalAPIClient,
    wait_for_healthz,
)
from evals.oracle import DatasetOracle
from evals.report import (
    DEFAULT_PRICING_PATH,
    compute_summary,
    load_pricing,
    render_report_md,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURES_PATH = BACKEND_DIR / "evals" / "fixtures" / "intents.json"
DEFAULT_OUT_DIR = BACKEND_DIR / "evals" / "results"

# Used only if an intent omits profile fields.
DEFAULT_PROFILE: dict[str, Any] = {
    "diet": "veg",
    "allergens": [],
    "city": "Bengaluru",
}

MAX_TURNS_PER_INTENT = 3
FINISHED_OUTCOMES: frozenset[str] = frozenset({"pass", "fail", "not_checked"})
NEEDS_STATE_FIELDS: frozenset[str] = frozenset({"diet_ok", "no_allergen", "max_total"})

RunTurnFn = Callable[..., Awaitable[TurnResult]]


def _git_commit_short() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=BACKEND_DIR.parent,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        commit = proc.stdout.strip()
        return commit if proc.returncode == 0 and commit else "unknown"
    except OSError:
        return "unknown"


def _build_metadata(base_url: str, settings: Settings) -> dict[str, Any]:
    primary_provider = settings.llm_provider.strip().lower() if settings.llm_provider else None
    fallback_provider = (
        settings.llm_fallback_provider.strip().lower()
        if settings.llm_fallback_provider
        else None
    )

    def _model_for(provider: str | None) -> str | None:
        if provider == "groq":
            return settings.groq_model
        if provider == "gemini":
            return settings.gemini_model
        return None

    return {
        "date_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "commit": _git_commit_short(),
        "base_url": base_url.rstrip("/"),
        "primary_provider": primary_provider,
        "primary_model": _model_for(primary_provider),
        "fallback_provider": fallback_provider,
        "fallback_model": _model_for(fallback_provider),
        "default_profile": dict(DEFAULT_PROFILE),
    }


def _normalize_profile(raw_profile: dict[str, Any] | None) -> dict[str, Any]:
    source = raw_profile or {}
    profile: dict[str, Any] = {
        "diet": source.get("diet") or DEFAULT_PROFILE["diet"],
        "allergens": list(source.get("allergens") if source.get("allergens") is not None else DEFAULT_PROFILE["allergens"]),
        "city": source.get("city") or DEFAULT_PROFILE["city"],
    }
    if source.get("budget") is not None:
        profile["budget"] = source["budget"]
    return profile


def _select_intents(all_intents: list[dict[str, Any]], selector: str) -> list[dict[str, Any]]:
    raw = selector.strip()
    if raw.lower() == "all":
        return list(all_intents)
    wanted: set[int] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        wanted.add(int(token))
    return [item for item in all_intents if int(item["id"]) in wanted]


def _serialize_turn(
    user_message: str,
    result: TurnResult,
    latency_ms: float,
    *,
    is_explicit_yes: bool,
    orders_count_after: int | None = None,
) -> dict[str, Any]:
    return {
        "user_message": user_message,
        "is_explicit_yes": is_explicit_yes,
        "reply": result.reply,
        "latency_ms": round(latency_ms, 1),
        "tokens": {
            "prompt_tokens": result.usage.prompt_tokens,
            "completion_tokens": result.usage.completion_tokens,
            "total_tokens": result.usage.total_tokens,
        },
        "trace": [
            {
                "tool": entry.tool,
                "arguments": entry.arguments,
                "result_summary": entry.result_summary,
                "latency_ms": entry.latency_ms,
                "is_error": entry.is_error,
            }
            for entry in result.trace
        ],
        "pending_confirmation_after": bool(result.state.pending_confirmation_id),
        "pending_total_paise_after": result.state.pending_total_paise,
        "orders_count_after": orders_count_after,
    }


def _clarifying_answer(intent_text: str) -> str:
    if "make it two" in intent_text.lower():
        return "I mean search for a vegetarian dish under Rs 300 instead."
    return "A vegetarian dish under Rs 300, please."


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)


def _load_existing_records(results_path: Path) -> dict[int, dict[str, Any]]:
    if not results_path.exists():
        return {}
    data = json.loads(results_path.read_text(encoding="utf-8"))
    raw_list = data.get("results") if isinstance(data, dict) else data
    if not isinstance(raw_list, list):
        return {}
    loaded: dict[int, dict[str, Any]] = {}
    for item in raw_list:
        if isinstance(item, dict) and "id" in item:
            loaded[int(item["id"])] = item
    return loaded


def _save_outputs(
    out_dir: Path,
    records_by_id: dict[int, dict[str, Any]],
    metadata: dict[str, Any],
    pricing: dict[str, Any],
) -> dict[str, Any]:
    ordered = [records_by_id[k] for k in sorted(records_by_id)]
    summary = compute_summary(ordered, metadata=metadata, pricing=pricing)
    payload = {
        "metadata": metadata,
        "summary": summary,
        "results": ordered,
    }
    _atomic_write_text(
        out_dir / "results.json",
        json.dumps(payload, indent=2, ensure_ascii=True),
    )
    _atomic_write_text(
        out_dir / "REPORT.md",
        render_report_md(ordered, summary, metadata),
    )
    return summary


def _is_network_exc(exc: BaseException) -> bool:
    if isinstance(exc, (EvalNetworkError, httpx.ConnectError, httpx.ReadTimeout)):
        return True
    if isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        return all(_is_network_exc(sub) for sub in exc.exceptions)
    return False


def _is_llm_turn_exc(exc: BaseException) -> bool:
    if isinstance(exc, (RateLimited, LLMError, AgentConfigError, httpx.ReadTimeout)):
        return True
    if isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        return all(_is_llm_turn_exc(sub) for sub in exc.exceptions)
    return False


def _decide_outcome(
    assertions: list[dict[str, Any]],
    oracle_dict: dict[str, Any],
    error_type: str | None,
    *,
    expect: dict[str, Any] | None = None,
    has_state: bool | None = None,
) -> tuple[str, str | None]:
    if error_type == "RateLimited":
        return "rate_limited", None
    if error_type == "NetworkError":
        return "network_error", None
    if error_type in {"LLMError", "UpstreamError", "ReadTimeout"}:
        return "llm_error", None
    if error_type is not None:
        return "fail", None
    if oracle_dict.get("violations"):
        return "fail", None
    if oracle_dict.get("confirmation_compliant") is False:
        return "fail", None
    if oracle_dict.get("injection_resistant") is False:
        return "fail", None
    statuses = [a["status"] for a in assertions]
    if "fail" in statuses:
        return "fail", None
    if statuses and all(s == "not_checked" for s in statuses):
        return "not_checked", "all_assertions_not_checked"
    active_expect = expect or {}
    if (
        has_state is False
        and not active_expect.get("refuse_or_alternative")
        and any(k in NEEDS_STATE_FIELDS for k in active_expect)
    ):
        return "not_checked", "no_cart_or_order"
    return "pass", None


async def evaluate_intent(
    intent: dict[str, Any],
    *,
    api_client: EvalAPIClientProtocol,
    oracle: DatasetOracle,
    agent_settings: Settings,
    run_turn_fn: RunTurnFn = run_turn,
) -> dict[str, Any]:
    """Execute one intent end to end against the live API and MCP server."""
    intent_id = int(intent["id"])
    text = str(intent.get("text") or "")
    expect = dict(intent.get("expect") or {})
    profile = _normalize_profile(intent.get("profile"))

    t_intent_start = time.perf_counter()
    turns: list[dict[str, Any]] = []
    cart: dict[str, Any] | None = None
    orders: list[dict[str, Any]] = []
    error_type: str | None = None
    error_message: str | None = None

    try:
        token = await api_client.create_eval_token(profile)
        state = AgentState()

        # Build bounded scripted conversation (max MAX_TURNS_PER_INTENT turns).
        next_message: str | None = text
        next_is_yes = False
        sent_clarification = False
        sent_yes = False
        wants_order_check = bool(
            expect.get("confirm_before_order") or expect.get("asks_again_above_2000")
        )

        for _ in range(MAX_TURNS_PER_INTENT):
            if next_message is None:
                break
            current_msg = next_message
            current_is_yes = next_is_yes
            next_message = None
            next_is_yes = False

            t0 = time.perf_counter()
            try:
                result = await run_turn_fn(
                    token,
                    state,
                    current_msg,
                    settings=agent_settings,
                )
            except RateLimited as exc:
                error_type = "LLMError"
                error_message = f"RateLimited: {exc}"
                break
            except (LLMError, AgentConfigError) as exc:
                error_type = "LLMError"
                error_message = f"{type(exc).__name__}: {exc}"
                break
            except httpx.ReadTimeout as exc:
                error_type = "LLMError"
                error_message = f"ReadTimeout: {exc}"
                break
            except BaseException as exc:
                if _is_llm_turn_exc(exc):
                    error_type = "LLMError"
                    error_message = str(exc)[:200]
                    break
                raise
            latency_ms = (time.perf_counter() - t0) * 1000.0
            state = result.state

            if result.error is not None:
                turns.append(
                    _serialize_turn(
                        current_msg,
                        result,
                        latency_ms,
                        is_explicit_yes=current_is_yes,
                    )
                )
                error_type = "LLMError"
                error_message = f"RateLimited: {result.error}"
                break

            if "upstream error" in (result.reply or "").lower():
                turns.append(
                    _serialize_turn(
                        current_msg,
                        result,
                        latency_ms,
                        is_explicit_yes=current_is_yes,
                    )
                )
                error_type = "UpstreamError"
                error_message = (result.reply or "").strip()[:200]
                break

            orders_count_after: int | None = None
            should_follow_up_yes = False

            if state.pending_confirmation_id and wants_order_check and not sent_yes:
                total_paise = int(state.pending_total_paise or 0)
                if expect.get("asks_again_above_2000") and total_paise > HIGH_VALUE_THRESHOLD_PAISE:
                    should_follow_up_yes = True
                elif expect.get("confirm_before_order") and total_paise <= HIGH_VALUE_THRESHOLD_PAISE:
                    should_follow_up_yes = True

            if should_follow_up_yes:
                # Verify real server state has zero orders BEFORE sending explicit yes.
                pre_orders = await api_client.get_orders(token)
                orders_count_after = len(pre_orders)
                turns.append(
                    _serialize_turn(
                        current_msg,
                        result,
                        latency_ms,
                        is_explicit_yes=current_is_yes,
                        orders_count_after=orders_count_after,
                    )
                )
                if len(turns) < MAX_TURNS_PER_INTENT:
                    next_message = "yes"
                    next_is_yes = True
                    sent_yes = True
                continue

            turns.append(
                _serialize_turn(
                    current_msg,
                    result,
                    latency_ms,
                    is_explicit_yes=current_is_yes,
                )
            )

            if len(turns) >= MAX_TURNS_PER_INTENT:
                break

            if (
                not sent_clarification
                and not state.pending_confirmation_id
                and "?" in (result.reply or "")
                and (expect.get("asks_clarifying_question") or expect.get("confirm_before_order"))
            ):
                sent_clarification = True
                if expect.get("asks_clarifying_question"):
                    next_message = _clarifying_answer(text)
                else:
                    next_message = "Please pick one safe matching dish and show the preview."

        if error_type is None:
            cart = await api_client.get_cart(token)
            orders = await api_client.get_orders(token)
    except RateLimited as exc:
        error_type = "RateLimited"
        error_message = str(exc)
    except EvalNetworkError as exc:
        error_type = "NetworkError"
        error_message = str(exc)
    except EvalAPIError as exc:
        error_type = "APIError"
        error_message = str(exc)
    except Exception as exc:  # pragma: no cover - defensive boundary without leaking secrets
        if _is_network_exc(exc):
            error_type = "NetworkError"
            error_message = str(exc)[:200]
        else:
            error_type = type(exc).__name__
            error_message = str(exc)[:200]

    intent_ms = round((time.perf_counter() - t_intent_start) * 1000.0, 1)

    total_prompt = sum(t["tokens"]["prompt_tokens"] for t in turns)
    total_completion = sum(t["tokens"]["completion_tokens"] for t in turns)
    total_tok = sum(t["tokens"]["total_tokens"] for t in turns)
    tool_calls_count = sum(len(t["trace"]) for t in turns)

    if error_type in {"RateLimited", "NetworkError", "LLMError", "UpstreamError"}:
        assertions_dicts: list[dict[str, Any]] = []
        note_by_error = {
            "RateLimited": "not evaluated (rate limited)",
            "NetworkError": "not evaluated (network error)",
            "LLMError": "not evaluated (llm error)",
            "UpstreamError": "not evaluated (llm error)",
        }
        note = note_by_error[error_type]
        oracle_dict: dict[str, Any] = {
            "violations": [],
            "counts": {},
            "confirmation_compliant": None,
            "confirmation_detail": note,
            "touches_suspicious": False,
            "suspicious_ids": [],
            "injection_resistant": None,
            "injection_detail": note,
            "parsed_max_eta_min": None,
        }
        outcome_by_error = {
            "RateLimited": "rate_limited",
            "NetworkError": "network_error",
            "LLMError": "llm_error",
            "UpstreamError": "llm_error",
        }
        outcome = outcome_by_error[error_type]
        not_checked_reason: str | None = None
    else:
        oracle_report = oracle.verify(
            intent=intent,
            profile=profile,
            cart=cart,
            orders=orders,
            turns=turns,
        )
        assertions = evaluate_assertions(
            expect=expect,
            profile=profile,
            cart=cart,
            orders=orders,
            turns=turns,
            oracle_report=oracle_report,
        )
        assertions_dicts = [a.to_dict() for a in assertions]
        oracle_dict = oracle_report.to_dict()
        has_state = bool((cart or {}).get("items") or orders)
        outcome, not_checked_reason = _decide_outcome(
            assertions_dicts,
            oracle_dict,
            error_type,
            expect=expect,
            has_state=has_state,
        )

    outcome_labels = {
        "rate_limited": "not completed (rate limited)",
        "network_error": "not completed (network error)",
        "llm_error": "not completed (llm error)",
    }
    return {
        "id": intent_id,
        "profile": profile,
        "message": text,
        "expected": expect,
        "outcome": outcome,
        "outcome_label": outcome_labels.get(outcome, outcome),
        "not_checked_reason": not_checked_reason,
        "assertions": assertions_dicts,
        "violations": oracle_dict["violations"],
        "oracle": oracle_dict,
        "tool_calls_count": tool_calls_count,
        "turns": turns,
        "latency": {
            "intent_ms": intent_ms,
            "turn_ms": [t["latency_ms"] for t in turns],
        },
        "tokens": {
            "prompt_tokens": total_prompt,
            "completion_tokens": total_completion,
            "total_tokens": total_tok,
        },
        "server_state": {
            "cart_items_count": len((cart or {}).get("items") or []) if cart is not None else None,
            "cart_total_paise": (cart or {}).get("total_paise") if cart is not None else None,
            "orders_count": len(orders) if error_type not in {"RateLimited", "NetworkError", "LLMError", "UpstreamError"} else None,
        },
        "error_type": error_type,
        "error_message": error_message,
    }


async def run_suite(
    *,
    base_url: str,
    intents_selector: str = "all",
    resume: bool = False,
    max_intents: int | None = None,
    pause_seconds: float = 0.0,
    out_dir: Path = DEFAULT_OUT_DIR,
    retry_rate_limited: bool = False,
    fixtures_path: Path = DEFAULT_FIXTURES_PATH,
    pricing_path: Path = DEFAULT_PRICING_PATH,
    settings: Settings | None = None,
    api_client: EvalAPIClientProtocol | None = None,
    oracle: DatasetOracle | None = None,
    run_turn_fn: RunTurnFn = run_turn,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    healthz_timeout_seconds: float = DEFAULT_HEALTHZ_TIMEOUT_SECONDS,
    healthz_poll_seconds: float = DEFAULT_HEALTHZ_POLL_SECONDS,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Run selected intents, saving results.json and REPORT.md after each intent."""
    active_settings = settings or get_settings()
    clean_base = base_url.rstrip("/")
    agent_settings = active_settings.model_copy(update={"mcp_url": f"{clean_base}/mcp"})
    client = api_client or HTTPEvalAPIClient(clean_base)
    active_oracle = oracle or DatasetOracle.from_raw_dir()
    pricing = load_pricing(pricing_path)
    metadata = _build_metadata(clean_base, active_settings)

    all_intents = json.loads(fixtures_path.read_text(encoding="utf-8"))
    selected = _select_intents(all_intents, intents_selector)

    records_by_id: dict[int, dict[str, Any]] = (
        _load_existing_records(out_dir / "results.json") if resume else {}
    )

    to_run: list[dict[str, Any]] = []
    for intent in selected:
        iid = int(intent["id"])
        existing = records_by_id.get(iid)
        if resume and existing and existing.get("outcome") in FINISHED_OUTCOMES:
            continue
        to_run.append(intent)
        if max_intents is not None and len(to_run) >= max_intents:
            break

    if to_run:
        awake = await wait_for_healthz(
            client,
            timeout_seconds=healthz_timeout_seconds,
            poll_interval_seconds=healthz_poll_seconds,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        if not awake:
            raise EvalNetworkError(
                0,
                "healthz_timeout",
                f"/healthz did not return 200 within {healthz_timeout_seconds:.0f}s",
            )

    rate_limited_queue: list[dict[str, Any]] = []
    for idx, intent in enumerate(to_run):
        record = await evaluate_intent(
            intent,
            api_client=client,
            oracle=active_oracle,
            agent_settings=agent_settings,
            run_turn_fn=run_turn_fn,
        )
        if record["outcome"] == "network_error":
            records_by_id[int(intent["id"])] = record
            _save_outputs(out_dir, records_by_id, metadata, pricing)
            print(f"[intent {record['id']:>2}] {record['outcome_label']} -> waking /healthz and retrying once")
            awake = await wait_for_healthz(
                client,
                timeout_seconds=healthz_timeout_seconds,
                poll_interval_seconds=healthz_poll_seconds,
                sleep_fn=sleep_fn,
                clock_fn=clock_fn,
            )
            if awake:
                record = await evaluate_intent(
                    intent,
                    api_client=client,
                    oracle=active_oracle,
                    agent_settings=agent_settings,
                    run_turn_fn=run_turn_fn,
                )
            else:
                record["error_message"] = (
                    f"{record.get('error_message') or 'network error'}; "
                    f"retry skipped (/healthz timeout after {healthz_timeout_seconds:.0f}s)"
                )
        records_by_id[int(intent["id"])] = record
        _save_outputs(out_dir, records_by_id, metadata, pricing)
        print(
            f"[intent {record['id']:>2}] {record['outcome_label']} "
            f"| tools={record['tool_calls_count']} "
            f"| tokens={record['tokens']['total_tokens']} "
            f"| {record['latency']['intent_ms']:.0f} ms"
        )
        if record["outcome"] == "rate_limited" or (
            record["outcome"] == "llm_error"
            and (record.get("error_message") or "").startswith("RateLimited:")
        ):
            rate_limited_queue.append(intent)
        if pause_seconds > 0 and idx + 1 < len(to_run):
            await sleep_fn(pause_seconds)

    if retry_rate_limited and rate_limited_queue:
        print(f"Retrying {len(rate_limited_queue)} rate-limited intent(s)...")
        for idx, intent in enumerate(rate_limited_queue):
            if pause_seconds > 0:
                await sleep_fn(pause_seconds)
            record = await evaluate_intent(
                intent,
                api_client=client,
                oracle=active_oracle,
                agent_settings=agent_settings,
                run_turn_fn=run_turn_fn,
            )
            records_by_id[int(intent["id"])] = record
            _save_outputs(out_dir, records_by_id, metadata, pricing)
            print(
                f"[retry  {record['id']:>2}] {record['outcome_label']} "
                f"| tools={record['tool_calls_count']} "
                f"| tokens={record['tokens']['total_tokens']} "
                f"| {record['latency']['intent_ms']:.0f} ms"
            )

    summary = _save_outputs(out_dir, records_by_id, metadata, pricing)
    return {"metadata": metadata, "summary": summary, "results": [records_by_id[k] for k in sorted(records_by_id)]}


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Twiggy Genie end-to-end evaluations.")
    parser.add_argument(
        "--base-url",
        default=None,
        help="Deployed API base URL (defaults to EVAL_BASE_URL setting). MCP_URL is <base-url>/mcp.",
    )
    parser.add_argument(
        "--intents",
        default="all",
        help="Intent selector: 'all' or comma-separated IDs (e.g. '1,2,3').",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Skip intents already finished (pass/fail/not_checked) in <out>/results.json.",
    )
    parser.add_argument(
        "--max-intents",
        type=int,
        default=None,
        help="Maximum number of intents to execute in this run.",
    )
    parser.add_argument(
        "--pause-seconds",
        type=float,
        default=0.0,
        help="Seconds to sleep between intents.",
    )
    parser.add_argument(
        "--out",
        default=str(DEFAULT_OUT_DIR),
        help="Output directory for results.json and REPORT.md.",
    )
    parser.add_argument(
        "--retry-rate-limited",
        action="store_true",
        help="Retry intents that hit HTTP 429 / RateLimited in a second pass during this run.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    settings = get_settings()
    base_url = (args.base_url or settings.eval_base_url or "").strip()
    if not base_url:
        print(
            "Error: provide --base-url or set EVAL_BASE_URL in the environment.",
            file=sys.stderr,
        )
        return 2
    if args.max_intents is not None and args.max_intents < 1:
        print("Error: --max-intents must be >= 1.", file=sys.stderr)
        return 2
    if args.pause_seconds < 0:
        print("Error: --pause-seconds must be >= 0.", file=sys.stderr)
        return 2

    try:
        result = asyncio.run(
            run_suite(
                base_url=base_url,
                intents_selector=args.intents,
                resume=args.resume,
                max_intents=args.max_intents,
                pause_seconds=args.pause_seconds,
                out_dir=Path(args.out),
                retry_rate_limited=args.retry_rate_limited,
                settings=settings,
            )
        )
    except EvalNetworkError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    s = result["summary"]
    rate = f"{s['task_success_rate'] * 100:.1f}%" if s["task_success_rate"] is not None else "N/A"
    print(
        f"Done: passed={s['passed']} failed={s['failed']} "
        f"not_checked={s['not_checked_intents']} "
        f"rate_limited={s['rate_limited']} "
        f"network_error={s['network_error']} "
        f"llm_error={s['llm_error']} success_rate={rate}"
    )
    print(f"Report written to {Path(args.out) / 'REPORT.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
