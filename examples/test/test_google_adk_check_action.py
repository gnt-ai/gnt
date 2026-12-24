"""Behavior tests for the gnt-guarded Google ADK refund example."""

import asyncio
from dataclasses import dataclass, field
from typing import Literal

import pytest

from src.google_adk_check_action import (
    DEFAULT_GNT_MCP_URL,
    CheckActionResult,
    CitedRule,
    GntMcpChecker,
    GuardedActionResult,
    _validated_mcp_url,
    build_gnt_toolset,
    build_refund_agent,
    build_refund_tool,
    execute_refund_order,
)


def _verdict(value: Literal["allowed", "blocked", "needs_human"]) -> CheckActionResult:
    """Build one deterministic gnt result for a guarded-action test."""
    return CheckActionResult(
        verdict=value,
        reason="Example policy result",
        cited_rules=[CitedRule(id="refund-policy", title="Refund policy")],
        rules_retrieved=1,
    )


def test_default_mcp_url_is_the_local_stack():
    """Default to the local gnt stack the issue asks for."""
    assert DEFAULT_GNT_MCP_URL == "http://localhost:8000/mcp/"
    assert _validated_mcp_url(DEFAULT_GNT_MCP_URL) == DEFAULT_GNT_MCP_URL


def test_mcp_url_accepts_absolute_https_endpoint():
    """Preserve a valid HTTPS endpoint for a hosted gnt deployment."""
    endpoint = "https://gnt.example.com/mcp/"

    assert _validated_mcp_url(endpoint) == endpoint


def test_mcp_url_normalizes_the_scheme():
    """Lowercase the scheme so the proxy check and MCP client both recognize it."""
    assert _validated_mcp_url("HTTP://localhost:8000/mcp/") == DEFAULT_GNT_MCP_URL


def test_mcp_url_rejects_cleartext_remote_transport():
    """Reject HTTP to a remote host before a bearer key can be attached."""
    with pytest.raises(ValueError, match="loopback"):
        _validated_mcp_url("http://example.com/mcp/")


def test_local_key_skips_the_environment_proxy(proxied_stack):
    """Send the key straight to the local stack even when HTTP_PROXY is set."""
    url, stack_seen, proxy_seen = proxied_stack

    async def connect() -> None:
        toolset = build_gnt_toolset(url, "test-key")
        try:
            await toolset.get_tools()
        finally:
            await toolset.close()

    # The fake stack answers 502, so connecting fails after the key is sent.
    with pytest.raises(Exception, match="502"):
        asyncio.run(connect())

    assert proxy_seen == []
    assert stack_seen[0] == "Bearer test-key"


@dataclass
class FakeChecker:
    """Record proposed actions and return one configured policy verdict."""

    result: CheckActionResult
    calls: list[tuple[str, str]] = field(default_factory=list)

    async def check_action(self, *, description: str, context: str) -> CheckActionResult:
        """Record the policy input before returning the configured result."""
        self.calls.append((description, context))
        return self.result


@dataclass
class FakeMcpTool:
    """Return one mapped MCP result without opening a network connection."""

    name: str
    response: object
    calls: list[dict[str, str]] = field(default_factory=list)

    async def run_async(self, *, args: dict[str, str], tool_context: object) -> object:
        """Record the direct tool call and return its configured result shape."""
        assert tool_context is None
        self.calls.append(args)
        return self.response


@dataclass
class FakeToolset:
    """Expose a fixed tool list the way ADK's McpToolset does."""

    tools: list[FakeMcpTool]

    async def get_tools(self) -> list[FakeMcpTool]:
        """Return the configured tools without connecting to a server."""
        return self.tools


def test_gnt_checker_accepts_structured_content_result():
    """Parse the structuredContent form of an MCP tool result."""
    tool = FakeMcpTool(
        name="check_action",
        response={"structuredContent": _verdict("allowed").model_dump(), "isError": False},
    )
    checker = GntMcpChecker(FakeToolset([tool]))

    result = asyncio.run(checker.check_action(description="Refund order", context="Example"))

    assert result.verdict == "allowed"
    assert tool.calls == [{"description": "Refund order", "context": "Example"}]


def test_gnt_checker_accepts_text_content_result():
    """Parse JSON text from an MCP server without a declared output schema."""
    tool = FakeMcpTool(
        name="check_action",
        response={
            "content": [{"type": "text", "text": _verdict("blocked").model_dump_json()}],
            "isError": False,
        },
    )
    checker = GntMcpChecker(FakeToolset([tool]))

    result = asyncio.run(checker.check_action(description="Refund order", context="Example"))

    assert result.verdict == "blocked"


def test_gnt_checker_rejects_error_result():
    """Fail closed instead of treating an MCP error as a policy verdict."""
    tool = FakeMcpTool(name="check_action", response={"isError": True, "content": []})
    checker = GntMcpChecker(FakeToolset([tool]))

    with pytest.raises(RuntimeError, match="error result"):
        asyncio.run(checker.check_action(description="Refund order", context="Example"))


def test_gnt_checker_requires_check_action_tool():
    """Fail clearly when the server does not expose the policy tool."""
    checker = GntMcpChecker(FakeToolset([]))

    with pytest.raises(RuntimeError, match="did not expose"):
        asyncio.run(checker.check_action(description="Refund order", context="Example"))


def test_allowed_verdict_checks_policy_before_executing_refund():
    """Execute the side effect only after gnt returns ``allowed``."""
    checker = FakeChecker(_verdict("allowed"))
    events: list[str] = []

    async def refund_action(order_id: str, amount: float) -> str:
        """Record the observable side effect used by this test."""
        events.append(f"refund:{order_id}:{amount:.2f}")
        return "mock action executed"

    result = asyncio.run(
        execute_refund_order(
            checker,
            order_id="#8021",
            amount=750,
            refund_action=refund_action,
        )
    )

    assert checker.calls == [
        (
            "Refund order #8021 for $750.00.",
            "The refund is a simulated side effect in the gnt Google ADK example.",
        )
    ]
    assert events == ["refund:#8021:750.00"]
    assert result == GuardedActionResult(status="executed", message="mock action executed")


def test_blocked_verdict_never_executes_refund():
    """Keep the side effect unreachable when gnt blocks the action."""
    checker = FakeChecker(_verdict("blocked"))
    executed = False

    async def refund_action(_order_id: str, _amount: float) -> str:
        """Fail the safety assertion if the blocked branch calls this function."""
        nonlocal executed
        executed = True
        return "should not run"

    result = asyncio.run(
        execute_refund_order(
            checker,
            order_id="#8021",
            amount=750,
            refund_action=refund_action,
        )
    )

    assert executed is False
    assert result.status == "blocked"
    assert "Refund policy" in result.message


def test_needs_human_verdict_never_executes_refund():
    """Keep the side effect unreachable while gnt awaits human approval."""
    checker = FakeChecker(_verdict("needs_human"))
    executed = False

    async def refund_action(_order_id: str, _amount: float) -> str:
        """Fail the safety assertion if the approval branch calls this function."""
        nonlocal executed
        executed = True
        return "should not run"

    result = asyncio.run(
        execute_refund_order(
            checker,
            order_id="#8021",
            amount=750,
            refund_action=refund_action,
        )
    )

    assert executed is False
    assert result.status == "needs_human"
    assert "ask a human" in result.message


def test_refund_tool_returns_guarded_result_dict():
    """Exercise the ADK function tool the model will call."""
    checker = FakeChecker(_verdict("blocked"))
    refund_order = build_refund_tool(checker)

    result = asyncio.run(refund_order("#8021", 750))

    assert checker.calls
    assert result["status"] == "blocked"
    assert "Refund policy" in result["message"]


def test_agent_exposes_only_the_guarded_refund_tool():
    """Keep check_action internal so the model cannot skip the policy check."""
    agent = build_refund_agent(FakeChecker(_verdict("allowed")), model="gemini-flash-latest")

    assert agent.name == "gnt_refund_agent"
    assert [tool.__name__ for tool in agent.tools] == ["refund_order"]


@pytest.mark.parametrize("amount", [float("nan"), float("inf"), float("-inf"), 0, -1, 750.001])
def test_execute_refund_order_rejects_invalid_amounts(amount):
    """Reject non-finite, non-positive, and fractional-cent amounts before checking."""
    checker = FakeChecker(_verdict("allowed"))

    with pytest.raises(ValueError, match="amount"):
        asyncio.run(execute_refund_order(checker, order_id="#8021", amount=amount))

    assert checker.calls == []
