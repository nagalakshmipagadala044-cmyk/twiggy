"""Terminal CLI for chatting with the Genie agent over MCP."""
from __future__ import annotations

import argparse
import asyncio
import sys

from app.agent.core import AgentState, run_turn
from app.agent.llm import AgentConfigError
from app.config import get_settings


def _print_trace(result_trace: list) -> None:
    if not result_trace:
        return
    print("\n--- tool trace ---")
    for idx, entry in enumerate(result_trace, 1):
        status_tag = "ERR" if entry.is_error else "OK"
        print(
            f"  {idx}. [{status_tag}] {entry.tool}({entry.arguments}) "
            f"-> {entry.result_summary} ({entry.latency_ms} ms)"
        )


async def _chat_loop(token: str) -> int:
    settings = get_settings()
    state = AgentState()
    print("Twiggy Genie CLI (type 'exit' or 'quit' to stop)")

    while True:
        try:
            user_message = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nbye.")
            return 0
        if not user_message:
            continue
        if user_message.lower() in {"exit", "quit"}:
            print("bye.")
            return 0

        try:
            result = await run_turn(token, state, user_message, settings=settings)
        except AgentConfigError as exc:
            print(f"config error: {exc}", file=sys.stderr)
            return 1

        state = result.state
        print(f"\ngenie> {result.reply}")
        _print_trace(result.trace)
        print(
            f"[tokens] prompt={result.usage.prompt_tokens} "
            f"completion={result.usage.completion_tokens} "
            f"total={result.usage.total_tokens}"
        )
        if result.error is not None:
            print(f"[rate_limited] providers={','.join(result.error.providers)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chat with the Twiggy Genie agent.")
    parser.add_argument(
        "--token",
        required=True,
        help="Bearer token for authenticating against MCP_URL.",
    )
    args = parser.parse_args(argv)
    return asyncio.run(_chat_loop(args.token))


if __name__ == "__main__":
    raise SystemExit(main())
