"""Plain tool-calling loop with code-enforced safety guardrails (no LangGraph)."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from app.agent.llm import (
    AgentConfigError,
    LLMClientProtocol,
    LLMError,
    OpenAICompatLLMClient,
    RateLimited,
)
from app.agent.mcp_client import (
    HIDDEN_MODEL_TOOLS,
    MCPClientProtocol,
    MCPToolResult,
    StreamableHTTPMCPClient,
)
from app.agent.prompts import (
    build_prompt_messages,
    compact_tool_payload,
    summarize_tool_result,
)
from app.agent.safety import (
    GUARDRAIL_ERROR_CODES,
    HIGH_VALUE_THRESHOLD_PAISE,
    format_guardrail_error,
    format_rupees,
    is_explicit_affirmative,
    is_high_value_confirmation,
)
from app.config import Settings, get_settings

MAX_TOOL_CALLS_PER_TURN = 8
MAX_MODEL_CALLS_PER_TURN = 6
MAX_SEARCH_CALLS_PER_TURN = 3
MAX_HISTORY_MESSAGES = 8


@dataclass
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def add(self, prompt: int, completion: int, total: int) -> None:
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        self.total_tokens += total


@dataclass
class ToolTraceEntry:
    tool: str
    arguments: dict[str, Any]
    result_summary: str
    latency_ms: int
    is_error: bool = False


@dataclass
class AgentState:
    messages: list[dict[str, Any]] = field(default_factory=list)
    mcp_tools: list[dict[str, Any]] | None = None
    pending_confirmation_id: str | None = None
    pending_total_paise: int | None = None
    pending_summary: str | None = None
    last_dish_ids: list[str] = field(default_factory=list)

    def clear_pending_confirmation(self) -> None:
        self.pending_confirmation_id = None
        self.pending_total_paise = None
        self.pending_summary = None


@dataclass
class TurnResult:
    reply: str
    trace: list[ToolTraceEntry]
    state: AgentState
    usage: TokenUsage
    error: RateLimited | None = None


def _record_dish_ids(state: AgentState, tool_name: str, payload: dict[str, Any]) -> None:
    found: list[str] = []
    if tool_name == "search_restaurants":
        for rest in payload.get("restaurants") or []:
            for dish in rest.get("dishes") or []:
                did = dish.get("id")
                if isinstance(did, str):
                    found.append(did)
    elif tool_name == "get_menu":
        for dish in payload.get("dishes") or []:
            did = dish.get("id")
            if isinstance(did, str):
                found.append(did)
    elif tool_name in {"add_to_cart", "view_cart", "preview_order"}:
        for item in payload.get("items") or []:
            did = item.get("dish_id")
            if isinstance(did, str):
                found.append(did)
    if found:
        state.last_dish_ids = list(dict.fromkeys(found))[:30]


async def _timed_tool_call(
    mcp: MCPClientProtocol,
    tool_name: str,
    arguments: dict[str, Any],
    trace: list[ToolTraceEntry],
) -> MCPToolResult:
    t0 = time.perf_counter()
    res = await mcp.call_tool(tool_name, arguments)
    latency_ms = int((time.perf_counter() - t0) * 1000)
    trace.append(
        ToolTraceEntry(
            tool=tool_name,
            arguments=dict(arguments),
            result_summary=summarize_tool_result(
                tool_name,
                res.payload,
                is_error=res.is_error,
            ),
            latency_ms=latency_ms,
            is_error=res.is_error,
        )
    )
    return res


def _canonical_search_key(arguments: dict[str, Any]) -> str:
    """Normalize search_restaurants arguments so identical searches are detected."""
    normalized: dict[str, Any] = {}
    for key, value in arguments.items():
        if value is None:
            continue
        if isinstance(value, str):
            stripped = " ".join(value.strip().lower().split())
            if stripped:
                normalized[key] = stripped
        elif isinstance(value, list):
            items = sorted(
                " ".join(str(v).strip().lower().split())
                for v in value
                if str(v).strip()
            )
            if items:
                normalized[key] = items
        else:
            normalized[key] = value
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"))


def _record_found_options(
    tool_name: str,
    safe_payload: dict[str, Any],
    found_labels: list[str],
) -> None:
    if tool_name == "search_restaurants":
        for rest in safe_payload.get("restaurants") or []:
            if not isinstance(rest, dict):
                continue
            rname = str(rest.get("name") or "").strip()
            dishes = [
                str(d.get("name")).strip()
                for d in (rest.get("dishes") or [])[:2]
                if isinstance(d, dict) and d.get("name")
            ]
            label = f"{rname} ({', '.join(dishes)})" if rname and dishes else (rname or ", ".join(dishes))
            if label and label not in found_labels:
                found_labels.append(label)
    elif tool_name == "get_menu":
        rname = str(safe_payload.get("name") or safe_payload.get("restaurant_id") or "").strip()
        dishes = [
            str(d.get("name")).strip()
            for d in (safe_payload.get("dishes") or [])[:3]
            if isinstance(d, dict) and d.get("name")
        ]
        if dishes:
            label = f"{rname}: {', '.join(dishes)}" if rname else ", ".join(dishes)
            if label not in found_labels:
                found_labels.append(label)


def _build_progress_fallback(
    trace: list[ToolTraceEntry],
    found_labels: list[str],
    empty_queries: list[str],
) -> str:
    """Summarize real progress so far and ask one concrete question."""
    if found_labels:
        sample = "; ".join(found_labels[:3])
        return f"So far I found: {sample}. Which one would you like me to add to your cart?"
    if empty_queries:
        shown = ", ".join(f"'{q}'" for q in empty_queries[:2])
        return (
            f"No matching options were returned for {shown} with your current profile and filters. "
            "Would you like me to browse safe alternatives or relax one filter?"
        )
    if trace:
        last = trace[-1]
        return (
            f"So far I checked {last.tool} ({last.result_summary}). "
            "Would you like me to try a different cuisine, dish, or price limit?"
        )
    return "I haven't picked a dish yet. Which cuisine, dish, or price limit would you like me to try?"


def _build_default_mcp_client(token: str, settings: Settings) -> StreamableHTTPMCPClient:
    if not settings.mcp_url or not settings.mcp_url.strip():
        raise AgentConfigError("Missing required setting: MCP_URL")
    return StreamableHTTPMCPClient(settings.mcp_url.strip(), token)


async def _handle_pending_confirmation(
    user_message: str,
    state: AgentState,
    mcp: MCPClientProtocol,
    trace: list[ToolTraceEntry],
    usage: TokenUsage,
) -> TurnResult | None:
    """Deterministically handle explicit confirmation of a pending preview."""
    assert state.pending_confirmation_id is not None
    assert state.pending_total_paise is not None

    total_paise = state.pending_total_paise
    conf_id = state.pending_confirmation_id
    is_high_value = total_paise > HIGH_VALUE_THRESHOLD_PAISE

    if is_high_value:
        if not is_high_value_confirmation(user_message, total_paise):
            if is_explicit_affirmative(user_message):
                reply = (
                    f"This order is above {format_rupees(HIGH_VALUE_THRESHOLD_PAISE)}. "
                    f"Please reply confirming the exact total of {format_rupees(total_paise)} "
                    f"({total_paise} paise) to place it."
                )
                state.messages.append({"role": "user", "content": user_message})
                state.messages.append({"role": "assistant", "content": reply})
                return TurnResult(reply=reply, trace=trace, state=state, usage=usage)
            return None
        place_args: dict[str, Any] = {
            "confirmation_id": conf_id,
            "high_value_ack_paise": total_paise,
        }
    else:
        if not is_explicit_affirmative(user_message):
            return None
        place_args = {"confirmation_id": conf_id}

    state.messages.append({"role": "user", "content": user_message})
    res = await _timed_tool_call(mcp, "place_order", place_args, trace)
    if res.is_error:
        code = str(res.payload.get("code") or "error")
        message = str(res.payload.get("message") or "Could not place order")
        if code == "APPROVAL_REQUIRED":
            reply = (
                "This order requires explicit approval in the web UI before it can be "
                "placed. Please approve it there and reply 'yes' again."
            )
        else:
            state.clear_pending_confirmation()
            if code in GUARDRAIL_ERROR_CODES:
                reply = format_guardrail_error(code, message)
            else:
                reply = f"I couldn't place the order ({code}: {message})."
        state.messages.append({"role": "assistant", "content": reply})
        return TurnResult(reply=reply, trace=trace, state=state, usage=usage)

    state.clear_pending_confirmation()
    order_id = res.payload.get("order_id", "")
    status_text = res.payload.get("status", "PLACED")
    eta = res.payload.get("eta_min")
    order_total = res.payload.get("total_paise", total_paise)
    eta_part = f" Estimated delivery: {eta} min." if eta is not None else ""
    reply = f"Order placed! Order ID: {order_id}. Status: {status_text}. Total: {format_rupees(int(order_total))}.{eta_part}"
    state.messages.append({"role": "assistant", "content": reply})
    return TurnResult(reply=reply, trace=trace, state=state, usage=usage)


async def run_turn(
    token: str,
    state: AgentState | None,
    user_message: str,
    *,
    settings: Settings | None = None,
    llm_client: LLMClientProtocol | None = None,
    mcp_client: MCPClientProtocol | None = None,
) -> TurnResult:
    """Run one conversational turn with bounded model/tool loops and code guardrails."""
    current_state = state if state is not None else AgentState()
    trace: list[ToolTraceEntry] = []
    usage = TokenUsage()
    active_settings = settings or get_settings()

    mcp = mcp_client or _build_default_mcp_client(token, active_settings)

    # 1. Code-enforced order placement when user explicitly confirms a pending preview.
    if current_state.pending_confirmation_id is not None and current_state.pending_total_paise is not None:
        confirmed_result = await _handle_pending_confirmation(
            user_message,
            current_state,
            mcp,
            trace,
            usage,
        )
        if confirmed_result is not None:
            return confirmed_result

    # Validate/build LLM client only when a model call is actually required.
    llm = llm_client or OpenAICompatLLMClient.from_settings(active_settings)

    # 2. List tools once per conversation; always strip place_order before model sees tools.
    if current_state.mcp_tools is None:
        raw_tools = await mcp.list_model_tools()
        current_state.mcp_tools = [
            tool
            for tool in raw_tools
            if tool.get("function", {}).get("name") not in HIDDEN_MODEL_TOOLS
        ]

    turn_start_idx = len(current_state.messages)
    working_messages = list(current_state.messages)
    working_messages.append({"role": "user", "content": user_message})

    tool_calls_used = 0
    model_calls_used = 0
    searches_used = 0
    seen_search_keys: set[str] = set()
    found_labels: list[str] = []
    empty_queries: list[str] = []
    blocked_dishes_this_turn: set[str] = set()
    last_guardrail_reply: str | None = None

    while model_calls_used < MAX_MODEL_CALLS_PER_TURN:
        prompt_messages = build_prompt_messages(
            working_messages,
            max_messages=MAX_HISTORY_MESSAGES,
            compress_before_index=turn_start_idx,
        )
        model_calls_used += 1
        try:
            response = await llm.chat(prompt_messages, tools=current_state.mcp_tools)
        except RateLimited as exc:
            # Preserve prior conversation and pending confirmation state unchanged.
            return TurnResult(
                reply="The assistant is temporarily rate limited. Please try again in a moment.",
                trace=trace,
                state=current_state,
                usage=usage,
                error=exc,
            )
        except LLMError as exc:
            return TurnResult(
                reply=f"Sorry, the assistant hit an upstream error ({exc}). Please try again.",
                trace=trace,
                state=current_state,
                usage=usage,
            )

        usage.add(
            response.usage.prompt_tokens,
            response.usage.completion_tokens,
            response.usage.total_tokens,
        )

        if not response.tool_calls:
            reply_text = (response.content or "").strip() or (
                last_guardrail_reply or "I'm ready to help with your order."
            )
            working_messages.append({"role": "assistant", "content": reply_text})
            current_state.messages = working_messages
            return TurnResult(reply=reply_text, trace=trace, state=current_state, usage=usage)

        assistant_tool_calls: list[dict[str, Any]] = []
        for tc in response.tool_calls:
            tc_dict: dict[str, Any] = {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.name,
                    "arguments": tc.raw_arguments,
                },
            }
            if tc.extra_content is not None:
                tc_dict["extra_content"] = tc.extra_content
            assistant_tool_calls.append(tc_dict)

        assistant_msg: dict[str, Any] = {
            "role": "assistant",
            "content": response.content,
            "tool_calls": assistant_tool_calls,
        }
        working_messages.append(assistant_msg)

        for tc in response.tool_calls:
            if tool_calls_used >= MAX_TOOL_CALLS_PER_TURN:
                stop_reply = last_guardrail_reply or _build_progress_fallback(
                    trace, found_labels, empty_queries
                )
                working_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": json.dumps(
                            {
                                "code": "TOOL_CALL_LIMIT",
                                "message": "Per-turn tool call limit reached",
                                "details": None,
                                "retryable": False,
                            },
                            separators=(",", ":"),
                        ),
                        "_summary": "ERROR TOOL_CALL_LIMIT",
                    }
                )
                working_messages.append({"role": "assistant", "content": stop_reply})
                current_state.messages = working_messages
                return TurnResult(
                    reply=stop_reply,
                    trace=trace,
                    state=current_state,
                    usage=usage,
                )

            # Defense in depth: never let the model execute place_order even if hallucinated.
            if tc.name in HIDDEN_MODEL_TOOLS:
                err_payload = {
                    "code": "TOOL_NOT_ALLOWED",
                    "message": "place_order can only run after explicit user confirmation",
                    "details": None,
                    "retryable": False,
                }
                working_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": json.dumps(err_payload, separators=(",", ":")),
                        "_summary": "ERROR TOOL_NOT_ALLOWED",
                    }
                )
                continue

            # Prevent retrying a dish already rejected by guardrails in this turn.
            target_dish = tc.arguments.get("dish_id")
            if (
                tc.name == "add_to_cart"
                and isinstance(target_dish, str)
                and target_dish in blocked_dishes_this_turn
            ):
                err_payload = {
                    "code": "DISH_BLOCKED",
                    "message": "This dish was already rejected by safety rules in this turn; search for a safe alternative instead.",
                    "details": {"dish_id": target_dish},
                    "retryable": False,
                }
                working_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": json.dumps(err_payload, separators=(",", ":")),
                        "_summary": f"ERROR DISH_BLOCKED {target_dish}",
                    }
                )
                continue

            # Never repeat an identical search or exceed 3 searches in a single turn.
            if tc.name == "search_restaurants":
                search_key = _canonical_search_key(tc.arguments)
                if search_key in seen_search_keys:
                    err_payload = {
                        "code": "DUPLICATE_SEARCH",
                        "message": "This exact search was already run in this turn; use previous results or ask one concrete question.",
                        "details": None,
                        "retryable": False,
                    }
                    working_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": json.dumps(err_payload, separators=(",", ":")),
                            "_summary": "ERROR DUPLICATE_SEARCH",
                        }
                    )
                    continue
                if searches_used >= MAX_SEARCH_CALLS_PER_TURN:
                    err_payload = {
                        "code": "SEARCH_LIMIT",
                        "message": "Maximum of 3 searches per turn reached; reply using what was found so far and ask one concrete question.",
                        "details": None,
                        "retryable": False,
                    }
                    working_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": json.dumps(err_payload, separators=(",", ":")),
                            "_summary": "ERROR SEARCH_LIMIT",
                        }
                    )
                    continue
                seen_search_keys.add(search_key)
                searches_used += 1

            # Any add_to_cart attempt after a preview invalidates the pending confirmation.
            if tc.name == "add_to_cart" and current_state.pending_confirmation_id is not None:
                current_state.clear_pending_confirmation()

            tool_calls_used += 1
            res = await _timed_tool_call(mcp, tc.name, tc.arguments, trace)
            summary = summarize_tool_result(tc.name, res.payload, is_error=res.is_error)

            if res.is_error:
                err_code = str(res.payload.get("code") or "error")
                err_msg = str(res.payload.get("message") or "")
                if err_code in GUARDRAIL_ERROR_CODES:
                    if isinstance(target_dish, str):
                        blocked_dishes_this_turn.add(target_dish)
                    last_guardrail_reply = format_guardrail_error(err_code, err_msg)
            else:
                _record_dish_ids(current_state, tc.name, res.payload)

            safe_payload = compact_tool_payload(tc.name, res.payload, is_error=res.is_error)
            if not res.is_error:
                _record_found_options(tc.name, safe_payload, found_labels)
                if tc.name == "search_restaurants" and not (safe_payload.get("restaurants") or []):
                    raw_q = tc.arguments.get("query") or tc.arguments.get("cuisine") or "your filters"
                    q_label = str(raw_q).strip()
                    if q_label and q_label not in empty_queries:
                        empty_queries.append(q_label)
            working_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "content": json.dumps(safe_payload, ensure_ascii=True, separators=(",", ":")),
                    "_summary": summary,
                }
            )

            # After preview_order succeeds, end the turn immediately with the exact summary.
            if tc.name == "preview_order" and not res.is_error:
                conf_id = res.payload.get("confirmation_id")
                total_paise = int(res.payload.get("total_paise", 0))
                preview_summary = str(res.payload.get("summary") or "").strip()
                current_state.pending_confirmation_id = str(conf_id) if conf_id else None
                current_state.pending_total_paise = total_paise
                current_state.pending_summary = preview_summary

                if total_paise > HIGH_VALUE_THRESHOLD_PAISE:
                    reply_text = (
                        f"{preview_summary}\n\n"
                        f"This order is above {format_rupees(HIGH_VALUE_THRESHOLD_PAISE)}. "
                        f"Reply confirming the exact total of {format_rupees(total_paise)} "
                        f"({total_paise} paise) to place it, or tell me what to change."
                    )
                else:
                    reply_text = (
                        f"{preview_summary}\n\n"
                        "Reply 'yes' to place this order, or tell me what to change."
                    )

                working_messages.append({"role": "assistant", "content": reply_text})
                current_state.messages = working_messages
                return TurnResult(
                    reply=reply_text,
                    trace=trace,
                    state=current_state,
                    usage=usage,
                )

    limit_reply = last_guardrail_reply or _build_progress_fallback(
        trace, found_labels, empty_queries
    )
    working_messages.append({"role": "assistant", "content": limit_reply})
    current_state.messages = working_messages
    return TurnResult(reply=limit_reply, trace=trace, state=current_state, usage=usage)
