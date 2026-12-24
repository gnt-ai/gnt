"""Google ADK refund example guarded by gnt's ``check_action`` MCP tool."""

from __future__ import annotations

import asyncio
import json
import math
import os
from collections.abc import Awaitable, Callable
from decimal import Decimal
from functools import partial
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

import httpx
from google.adk.agents import LlmAgent
from google.adk.runners import InMemoryRunner
from google.adk.tools.mcp_tool import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import StreamableHTTPConnectionParams
from google.genai import types
from pydantic import BaseModel

DEFAULT_GNT_MCP_URL = "http://localhost:8000/mcp/"
DEFAULT_GOOGLE_ADK_MODEL = "gemini-flash-latest"
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


class CitedRule(BaseModel):
    """Identify an approved rule cited by gnt's policy verdict."""

    id: str
    title: str


class CheckActionResult(BaseModel):
    """Validate the structured result returned by gnt's ``check_action`` tool."""

    verdict: Literal["allowed", "blocked", "needs_human"]
    reason: str
    cited_rules: list[CitedRule]
    rules_retrieved: int


class GuardedActionResult(BaseModel):
    """Describe whether the mock refund was executed or withheld."""

    status: Literal["executed", "blocked", "needs_human"]
    message: str


class GntChecker(Protocol):
    """Define the small gnt boundary needed by the Google ADK tool."""

    async def check_action(self, *, description: str, context: str) -> CheckActionResult:
        """Return gnt's policy verdict for one proposed action."""


RefundAction = Callable[[str, float], Awaitable[str]]


class GntMcpChecker:
    """Call gnt through Google ADK's streamable-HTTP MCP toolset.

    The toolset is used programmatically inside the refund tool rather than
    exposed to the model, so the model cannot skip the policy check.
    """

    def __init__(self, toolset: McpToolset):
        """Store the configured MCP toolset used for direct policy checks."""
        self._toolset = toolset

    async def check_action(self, *, description: str, context: str) -> CheckActionResult:
        """Call ``check_action`` and validate its structured response."""
        tools = await self._toolset.get_tools()
        check_action = next((tool for tool in tools if tool.name == "check_action"), None)
        if check_action is None:
            raise RuntimeError("gnt MCP server did not expose a check_action tool")

        # A direct call needs no ADK tool context; ADK supplies one itself
        # when it runs a tool on behalf of the model.
        response = await check_action.run_async(
            args={"description": description, "context": context},
            tool_context=None,
        )
        return CheckActionResult.model_validate(_structured_payload(response))


def _structured_payload(response: Any) -> dict[str, Any]:
    """Extract a JSON object from an MCP result's structured or text forms."""
    if isinstance(response, dict):
        if response.get("isError") or response.get("is_error"):
            raise RuntimeError("gnt check_action returned an error result")
        if "verdict" in response:
            return response
        for key in ("structuredContent", "structured_content"):
            candidate = response.get(key)
            if isinstance(candidate, dict):
                return candidate
        for block in response.get("content", []):
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                candidate = json.loads(block["text"])
                if isinstance(candidate, dict):
                    return candidate
    if isinstance(response, str):
        candidate = json.loads(response)
        if isinstance(candidate, dict):
            return candidate

    # Retain compatibility with callers that expose the original MCP result object.
    for candidate in (
        getattr(response, "structured_content", None),
        getattr(response, "structuredContent", None),
        getattr(response, "data", None),
    ):
        if isinstance(candidate, dict):
            return candidate
    for block in getattr(response, "content", []):
        text = getattr(block, "text", None)
        if isinstance(text, str):
            candidate = json.loads(text)
            if isinstance(candidate, dict):
                return candidate

    raise ValueError("gnt returned check_action in an unexpected response shape")


async def mock_refund(order_id: str, amount: float) -> str:
    """Simulate the side effect that must remain behind the gnt verdict."""
    return f"Mock refund executed for order {order_id}: ${amount:.2f}."


def _cited_rules(result: CheckActionResult) -> str:
    """Render the policy citations included in a non-allowed verdict."""
    if not result.cited_rules:
        return "No rule was cited."
    titles = ", ".join(rule.title for rule in result.cited_rules)
    return f"Cited rule(s): {titles}."


async def execute_refund_order(
    checker: GntChecker,
    *,
    order_id: str,
    amount: float,
    refund_action: RefundAction = mock_refund,
) -> GuardedActionResult:
    """Check gnt immediately before executing the supplied refund action."""
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("amount must be a finite value greater than zero")
    if Decimal(str(amount)).as_tuple().exponent < -2:
        raise ValueError("amount must not include fractional cents")
    check = await checker.check_action(
        description=f"Refund order {order_id} for ${amount:.2f}.",
        context="The refund is a simulated side effect in the gnt Google ADK example.",
    )

    # The side effect is reachable only from the explicit allowed branch.
    if check.verdict == "allowed":
        return GuardedActionResult(
            status="executed",
            message=await refund_action(order_id, amount),
        )
    if check.verdict == "blocked":
        return GuardedActionResult(
            status="blocked",
            message=f"Action was not executed: {check.reason} {_cited_rules(check)}",
        )
    return GuardedActionResult(
        status="needs_human",
        message=(
            "Action was not executed; ask a human to approve it: "
            f"{check.reason} {_cited_rules(check)}"
        ),
    )


def build_refund_tool(
    checker: GntChecker,
    refund_action: RefundAction = mock_refund,
) -> Callable[[str, float], Awaitable[dict[str, str]]]:
    """Build the ADK function tool that guards the mock refund with gnt."""

    async def refund_order(order_id: str, amount: float) -> dict[str, str]:
        """Refund an order only after gnt's policy check allows it.

        Args:
            order_id: Order identifier to refund.
            amount: Refund amount in US dollars; must be greater than zero.
        """
        if not order_id:
            raise ValueError("order_id must not be empty")
        result = await execute_refund_order(
            checker,
            order_id=order_id,
            amount=amount,
            refund_action=refund_action,
        )
        return result.model_dump()

    return refund_order


def build_refund_agent(checker: GntChecker, model: str | None = None) -> LlmAgent:
    """Build a Google ADK agent exposing one gnt-guarded refund tool."""
    selected_model = model or os.getenv("GOOGLE_ADK_MODEL", DEFAULT_GOOGLE_ADK_MODEL)
    return LlmAgent(
        name="gnt_refund_agent",
        model=selected_model,
        description="Refunds an order only when gnt's policy check allows it.",
        instruction=(
            "Help with the refund request by calling refund_order exactly once. "
            "Report the guarded result without claiming an unexecuted refund succeeded."
        ),
        tools=[build_refund_tool(checker)],
    )


def _required_environment(name: str) -> str:
    """Read a required environment value without exposing it in errors or output."""
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"{name} is required; copy examples/.env.example and set it")
    return value


def _validated_mcp_url(value: str) -> str:
    """Allow HTTPS anywhere, but cleartext HTTP only for a local gnt stack.

    The bearer key must never travel over cleartext to a remote host; the
    default local stack on loopback is the one exception the issue asks for.
    """
    parsed = urlsplit(value)
    scheme = parsed.scheme.lower()
    if (scheme == "https" and parsed.hostname) or (
        scheme == "http" and parsed.hostname in _LOOPBACK_HOSTS
    ):
        return parsed.geturl()  # lowercases the scheme, which the MCP clients expect
    raise ValueError(
        "GNT_MCP_URL must be an absolute HTTPS URL, or HTTP on a loopback host "
        "for a local gnt stack"
    )


def build_gnt_toolset(gnt_url: str, gnt_key: str) -> McpToolset:
    """Connect to gnt's MCP server without exposing the key to a cleartext proxy."""
    # Plain HTTP is only allowed to localhost. Ignore proxy settings there, or an
    # HTTP_PROXY without a matching NO_PROXY would be sent the key in cleartext.
    return McpToolset(
        connection_params=StreamableHTTPConnectionParams(
            url=gnt_url,
            headers={"Authorization": f"Bearer {gnt_key}"},
            httpx_client_factory=partial(
                httpx.AsyncClient, trust_env=gnt_url.startswith("https://")
            ),
        ),
        tool_filter=["check_action"],
    )


async def main() -> None:
    """Run the guarded refund example against the configured gnt MCP server."""
    gnt_key = _required_environment("GNT_MCP_KEY")
    gnt_url = _validated_mcp_url(os.getenv("GNT_MCP_URL", DEFAULT_GNT_MCP_URL))
    toolset = build_gnt_toolset(gnt_url, gnt_key)
    agent = build_refund_agent(GntMcpChecker(toolset))
    runner = InMemoryRunner(agent=agent, app_name="gnt-google-adk-example")

    try:
        session = await runner.session_service.create_session(
            app_name="gnt-google-adk-example",
            user_id="example-user",
        )
        message = types.Content(
            role="user",
            parts=[types.Part(text="Refund order #8021 for $750.")],
        )
        async for event in runner.run_async(
            user_id="example-user",
            session_id=session.id,
            new_message=message,
        ):
            if event.is_final_response() and event.content and event.content.parts:
                text = "".join(part.text or "" for part in event.content.parts)
                if text:
                    print(text)
    finally:
        await runner.close()
        await toolset.close()


if __name__ == "__main__":
    asyncio.run(main())
