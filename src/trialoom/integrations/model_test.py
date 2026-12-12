"""Run a local Chat Completions client against templates selected on a Trialoom server."""

import argparse
import asyncio
import json
import os
from importlib import import_module
from typing import Any
from urllib.error import HTTPError

from trialoom.environment_catalog import MAX_SUITE_WORKFLOWS
from trialoom.integrations.calendar import CalendarTools
from trialoom.integrations.pydantic_ai import make_calendar_tools
from trialoom.integrations.remote import (
    RemoteHTTP,
    check_base_url,
    run_remote_agent,
    run_remote_suite,
)
from trialoom.integrations.runner import CompletionClaim
from trialoom.scoring import MAX_ASSESSMENT_SPACES


async def check_batch_size(host: RemoteHTTP, environments: list[str], repeat: int) -> None:
    """Reject oversized assessments before spending any model requests."""
    if len(environments) * repeat * MAX_SUITE_WORKFLOWS <= MAX_ASSESSMENT_SPACES:
        return
    counts: dict[str, int] = {}
    for ref in environments:
        if ref not in counts:
            definition = await asyncio.to_thread(host.request, f"v1/environments/{ref}")
            counts[ref] = len(definition["test_points"]) if "test_points" in definition else 1
    per_round = sum(counts[ref] for ref in environments)
    planned = per_round * repeat
    if planned > MAX_ASSESSMENT_SPACES:
        rounds = MAX_ASSESSMENT_SPACES // per_round
        suggestion = f"Use --repeat {rounds} or fewer." if rounds else "Select fewer environments."
        raise ValueError(
            f"Batch requires {planned} spaces ({per_round} per round), "
            f"exceeding the assessment limit of {MAX_ASSESSMENT_SPACES}. {suggestion}"
        )


def make_model_callback(model: Any, max_requests: int) -> Any:
    sdk = import_module("pydantic_ai")
    limits = import_module("pydantic_ai.usage").UsageLimits(request_limit=max_requests)

    async def callback(task: str, tools: CalendarTools) -> CompletionClaim:
        names = tools.schemas()
        finish = "finish_task"
        while finish in names:
            finish += "_"
        agent = sdk.Agent(
            model,
            tools=make_calendar_tools(tools),
            output_type=sdk.ToolOutput(CompletionClaim, name=finish, strict=False),
            instructions="Carry out the task with the supplied tools. Use tool receipts to "
            "check what happened. Report completed, blocked or failed.",
            model_settings={"temperature": 0, "max_tokens": 2048, "parallel_tool_calls": False},
            retries=0,
        )
        agent.instrument = False
        return CompletionClaim.model_validate((await agent.run(task, usage_limits=limits)).output)

    return callback


async def model_test(args: argparse.Namespace, host: RemoteHTTP) -> int:
    if min(args.repeat, args.max_requests) < 1 or not args.model.strip():
        raise ValueError("Provide a model and positive budgets")
    check_base_url(args.base_url)
    if args.base_url.rstrip("/").endswith("/chat/completions"):
        raise ValueError("Pass the provider base URL before /chat/completions")
    api_key = os.environ.get("TRIALOOM_API_KEY", "").strip()
    if not api_key:
        raise ValueError("Set TRIALOOM_API_KEY in the client environment")
    await check_batch_size(host, args.environment, args.repeat)
    try:
        import_module("pydantic_ai")
        openai = import_module("openai")
    except ModuleNotFoundError as exc:
        raise ValueError("Install the optional trialoom[agent] dependencies") from exc
    provider = import_module("pydantic_ai.providers.openai").OpenAIProvider
    profile = import_module("pydantic_ai.profiles.openai").OpenAIModelProfile
    model_class = import_module("pydantic_ai.models.openai").OpenAIChatModel
    planned = args.repeat * len(args.environment)
    outcomes: list[dict[str, Any]] = []
    exit_code = 0
    async with openai.AsyncOpenAI(
        api_key=api_key, base_url=args.base_url, max_retries=0, timeout=45
    ) as client:
        model = model_class(
            args.model,
            provider=provider(openai_client=client),
            profile=profile(openai_supports_strict_tool_definition=False),
        )

        callback = make_model_callback(model, args.max_requests)

        for repetition in range(1, args.repeat + 1):
            for ref in args.environment:
                row: dict[str, Any] = {
                    "environment": ref,
                    "repetition": repetition,
                    "complete": False,
                }
                outcomes.append(row)
                payload = {"environment": ref, "agent_name": args.agent_name or args.model}
                if args.capability is not None:
                    payload["capabilities"] = args.capability
                try:
                    definition = await asyncio.to_thread(host.request, f"v1/environments/{ref}")
                    if "test_points" in definition:
                        suite = await asyncio.to_thread(host.request, "v1/suites", payload)
                        suite_id = row["suite_id"] = suite["suite_id"]
                        claims = await run_remote_suite(
                            callback,
                            url=args.url,
                            suite_id=suite_id,
                            token=suite["agent_token"],
                            stop_on_error=True,
                        )
                        errors = [item["error_type"] for item in claims if "error_type" in item]
                        if errors:
                            row["client_error"] = errors[0]
                            await asyncio.to_thread(
                                host.request, f"v1/suites/{suite_id}/cancel", {}
                            )
                        report = await asyncio.to_thread(
                            host.request, f"v1/suites/{suite_id}/result"
                        )
                        points = report["test_points"]
                        status = (
                            "ERROR"
                            if report["status"] != "FINISHED"
                            or any(p["status"] == "ERROR" for p in points)
                            else "PASS"
                            if all(p["status"] == "PASS" for p in points)
                            else "FAIL"
                        )
                        row.update(
                            status=status,
                            execution_status="OK" if status != "ERROR" else report["status"],
                            environment_status=status,
                            score=report["score"],
                            qualified=report["qualified_points"] == report["planned"],
                            space_ids=[p["space_id"] for p in points if p["space_id"]],
                            complete=status != "ERROR" and report["completed"] == report["planned"],
                        )
                        if status == "ERROR":
                            exit_code = 2
                            break
                        continue
                    space = await asyncio.to_thread(host.request, "v1/spaces", payload)
                    sid = row["space_id"] = space["space_id"]
                    try:
                        async with asyncio.timeout(space["budget"]["timeout_seconds"]):
                            await run_remote_agent(
                                callback,
                                url=args.url,
                                space_id=sid,
                                token=space["agent_token"],
                                include_now=True,
                            )
                    except Exception as exc:
                        row["client_error"] = type(exc).__name__
                    report = await asyncio.to_thread(host.request, f"v1/spaces/{sid}/result")
                    result = report.get("result", {})
                    row.update(
                        status=result.get("status", "ERROR"),
                        execution_status=result.get("execution_status", report.get("status")),
                        environment_status=result.get("environment_status"),
                    )
                    if "assessment" in report:
                        row["score"] = report["assessment"]["score"]
                        row["qualified"] = report["assessment"]["qualified"]
                    row["complete"] = (
                        row["status"] in {"PASS", "FAIL"} and "client_error" not in row
                    )
                except HTTPError as exc:
                    row.update(status="ERROR", http_status=exc.code)
                    if exc.code == 422:
                        detail = json.load(exc)
                        if detail.get("error") == "NOT_APPLICABLE":
                            row.update(
                                status="NOT_APPLICABLE",
                                missing_capabilities=detail.get("missing_capabilities", []),
                            )
                    exc.close()
                except OSError as exc:
                    row.update(status="ERROR", client_error=type(exc).__name__)
                if row["status"] == "ERROR" or "client_error" in row:
                    exit_code = 2
                    break
                if row["status"] != "PASS":
                    exit_code = 1
            if exit_code == 2:
                break
    ids = [
        sid
        for row in outcomes
        for sid in row.get("space_ids", [row["space_id"]] if "space_id" in row else [])
    ]
    business: dict[str, Any] = {"decision": "INSUFFICIENT_EVIDENCE", "groups": []}
    if ids:
        try:
            business = await asyncio.to_thread(host.request, "v1/assessments", {"space_ids": ids})
        except OSError as exc:
            business["error_type"] = type(exc).__name__
            exit_code = 2
    executed = sum(row["complete"] for row in outcomes)
    skipped = sum(row["status"] == "NOT_APPLICABLE" for row in outcomes)
    coverage = {
        "executed": executed,
        "skipped": skipped,
        "errors": len(outcomes) - executed - skipped,
        "not_started": planned - len(outcomes),
    }
    complete = executed == planned
    if not complete and business["decision"] == "MET":
        business["decision"] = "INSUFFICIENT_EVIDENCE"
    if exit_code != 2:
        exit_code = {"MET": 0, "NOT_MET": 1, "INSUFFICIENT_EVIDENCE": 3}[business["decision"]]
    print(
        json.dumps(
            {
                "model": args.model,
                "planned": planned,
                "processed": len(outcomes),
                "complete": complete,
                "coverage": coverage,
                "status": "ERROR" if exit_code == 2 else business["decision"],
                "results": outcomes,
                "business_assessment": business,
            },
            ensure_ascii=True,
        )
    )
    return exit_code
