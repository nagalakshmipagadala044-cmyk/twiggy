"""Official MCP v1.30.0 Streamable HTTP client wrapper for the Genie agent."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from app.agent.prompts import strip_forbidden_fields, to_openai_tool

# Never expose place_order to the LLM; agent code invokes it deterministically.
HIDDEN_MODEL_TOOLS: frozenset[str] = frozenset({"place_order"})


@dataclass(frozen=True)
class MCPToolResult:
    is_error: bool
    payload: dict[str, Any]


class MCPClientProtocol(Protocol):
    async def list_model_tools(self) -> list[dict[str, Any]]: ...

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> MCPToolResult: ...


def _extract_tool_payload(result: Any) -> MCPToolResult:
    is_error = bool(getattr(result, "isError", False))
    structured = getattr(result, "structuredContent", None)
    if not is_error and isinstance(structured, dict):
        return MCPToolResult(is_error=False, payload=strip_forbidden_fields(structured))

    content = getattr(result, "content", None) or []
    for block in content:
        text = getattr(block, "text", None)
        if isinstance(text, str):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return MCPToolResult(
                        is_error=is_error,
                        payload=strip_forbidden_fields(parsed),
                    )
            except ValueError:
                return MCPToolResult(
                    is_error=is_error,
                    payload={"message": text[:300]},
                )

    if is_error:
        return MCPToolResult(
            is_error=True,
            payload={"code": "tool_error", "message": "Tool call failed", "details": None, "retryable": False},
        )
    return MCPToolResult(is_error=False, payload={})


class StreamableHTTPMCPClient:
    """Connects to MCP_URL via mcp==1.30.0 streamablehttp_client with bearer auth."""

    def __init__(self, mcp_url: str, token: str, *, timeout: float = 30.0) -> None:
        self._mcp_url = mcp_url
        self._headers = {"Authorization": f"Bearer {token}"}
        self._timeout = timeout

    async def list_model_tools(self) -> list[dict[str, Any]]:
        """Fetch tools once and convert schemas to OpenAI format, excluding place_order."""
        async with streamablehttp_client(
            self._mcp_url,
            headers=self._headers,
            timeout=self._timeout,
        ) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                listed = await session.list_tools()
                return [
                    to_openai_tool(tool.name, tool.description, tool.inputSchema)
                    for tool in listed.tools
                    if tool.name not in HIDDEN_MODEL_TOOLS
                ]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> MCPToolResult:
        """Invoke a single MCP tool over Streamable HTTP and return structured data only."""
        async with streamablehttp_client(
            self._mcp_url,
            headers=self._headers,
            timeout=self._timeout,
        ) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(name, arguments)
                return _extract_tool_payload(result)
