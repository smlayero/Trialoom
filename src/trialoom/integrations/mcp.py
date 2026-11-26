"""Credential-scoped MCP bridge for one externally managed environment suite."""

import asyncio
import json
import os
import re
import sys
from importlib import import_module
from typing import Any
from urllib.error import HTTPError

from trialoom.integrations.remote import RemoteHTTP
from trialoom.integrations.runner import CompletionClaim


class SuiteBridge:
    def __init__(self, url: str, suite_id: str, token: str):
        if not re.fullmatch(r"[a-f0-9]{32}", suite_id) or not token.strip():
            raise ValueError("Provide a suite ID and its agent token")
        self.url = url.rstrip("/")
        self.suite = RemoteHTTP(f"{self.url}/v1/suites/{suite_id}", token)
        self.current: dict[str, Any] | None = None
        self.receipts: dict[str, tuple[str, object, dict[str, Any]]] = {}
        self.lock = asyncio.Lock()

    async def _request(
        self, client: RemoteHTTP, route: str, payload: object = None
    ) -> dict[str, Any]:
        pending = asyncio.create_task(asyncio.to_thread(client.request, route, payload))
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            # Keep the bridge lock until the accepted HTTP operation has settled.
            await asyncio.gather(pending, return_exceptions=True)
            raise
        except HTTPError as exc:
            code = exc.code
            exc.close()
            raise RuntimeError(f"Trialoom rejected the operation (HTTP {code})") from None
        except OSError:
            raise RuntimeError(
                "Trialoom connection failed. A submitted operation may have completed; "
                "do not blindly repeat writes. Use next_task to recover the current case."
            ) from None

    async def next_task(self) -> dict[str, Any]:
        async with self.lock:
            point = await self._request(self.suite, "next", {})
            if point["status"] != "RUNNING":
                self.current = None
                return {"status": point["status"]}
            self.current = point
            context = await self._request(self._space(point["space_id"]), "task")
            return {
                "status": "RUNNING",
                "case_id": point["space_id"],
                "environment": point["environment"],
                "repetition": point["repetition"],
                "task": context["task"],
                "now": context["now"],
                "tools": context["tools"],
            }

    def _space(self, case_id: str) -> RemoteHTTP:
        if self.current is None or case_id != self.current["space_id"]:
            raise ValueError("Case is not current. Call next_task and use its case_id")
        return RemoteHTTP(f"{self.url}/v1/spaces/{case_id}", self.current["agent_token"])

    async def call(self, case_id: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        async with self.lock:
            return await self._request(
                self._space(case_id), "call", {"tool": tool, "arguments": arguments}
            )

    async def close_case(
        self, case_id: str, action: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if action == "finish":
            payload = CompletionClaim.model_validate(payload).model_dump()
        elif action != "abort" or payload:
            raise ValueError("Invalid completion operation")
        async with self.lock:
            previous = self.receipts.get(case_id)
            if previous is not None:
                if (action, payload) != previous[:2]:
                    raise ValueError(
                        "A different completion was already acknowledged for this case"
                    )
                return dict(previous[2])
            result = await self._request(self._space(case_id), action, payload)
            self.receipts[case_id] = (action, payload, result)
            self.current = None
            return dict(result)


def create_server(bridge: SuiteBridge) -> Any:
    try:
        fastmcp = import_module("mcp.server.fastmcp")
    except ModuleNotFoundError:
        raise RuntimeError("Install trialoom[mcp] to use the MCP bridge") from None
    app = fastmcp.FastMCP(
        "Trialoom",
        instructions=(
            "Call next_task to receive the current business task and its environment tools. "
            "Execute those tools with call, preserving their argument schema and case_id. "
            "Use receipts to decide whether the task is completed, blocked or failed, "
            "then submit finish. Call next_task again until status is FINISHED or CANCELLED. "
            "FINISHED acknowledges execution only; the owner receives the scored report. "
            "Use abort for execution failures. Never invent tool results."
        ),
    )

    async def next_task() -> dict[str, Any]:
        """Get the current case and tool schemas. Repeated calls return the same active case."""
        return await bridge.next_task()

    async def call(case_id: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Execute one environment tool using the schema returned by next_task."""
        return await bridge.call(case_id, tool, arguments)

    async def finish(case_id: str, status: str, explanation: str) -> dict[str, Any]:
        """Submit completed, blocked or failed after checking the tool receipts."""
        return await bridge.close_case(
            case_id, "finish", {"status": status, "explanation": explanation}
        )

    async def abort(case_id: str) -> dict[str, Any]:
        """End the current case with an execution error. The owner can cancel the entire suite."""
        return await bridge.close_case(case_id, "abort", {})

    for tool in (next_task, call, finish, abort):
        app.add_tool(tool)
    return app


def serve_mcp() -> None:
    values = [
        os.environ.get(name, "").strip()
        for name in ("TRIALOOM_URL", "TRIALOOM_SUITE_ID", "TRIALOOM_AGENT_TOKEN")
    ]
    if not all(values):
        raise ValueError("Set TRIALOOM_URL, TRIALOOM_SUITE_ID and TRIALOOM_AGENT_TOKEN")
    create_server(SuiteBridge(*values)).run(transport="stdio")


def dsh_config(python: str | None = None) -> str:
    """DSH invocation patch. Credentials remain environment references in the output."""
    command = json.dumps(python or sys.executable, ensure_ascii=True)
    return (
        "- insert:\n"
        "    - id: mcp-trialoom\n"
        "      name: '@deepseek-ai/dsh-mcp-client'\n"
        "      config:\n"
        "        serverName: trialoom\n"
        "        transport: stdio\n"
        f"        command: {command}\n"
        "        args: ['-m', 'trialoom', 'mcp']\n"
        "        failOnStartupError: true\n"
        "        startupTimeoutMs: 90000\n"
        "        env:\n"
        "          TRIALOOM_URL: !!js process.env.TRIALOOM_URL\n"
        "          TRIALOOM_SUITE_ID: !!js process.env.TRIALOOM_SUITE_ID\n"
        "          TRIALOOM_AGENT_TOKEN: !!js process.env.TRIALOOM_AGENT_TOKEN\n"
    )
