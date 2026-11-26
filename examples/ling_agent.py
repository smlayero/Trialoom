"""Real PydanticAI loop against Ling or an explicit OpenAI-compatible endpoint.

uv sync --extra agent
uv run --extra agent python examples/ling_agent.py --model Ling-3.1-flash
"""

import argparse
import asyncio
import hashlib
import json
import math
import os
import sys
import time
from collections import Counter
from copy import deepcopy
from importlib.metadata import version
from itertools import product
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic_ai import Agent, ToolOutput, capture_run_messages
from pydantic_ai.exceptions import ModelHTTPError, UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import ModelMessagesTypeAdapter
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import RunUsage, UsageLimits

from trialoom.api import Run
from trialoom.contracts.models import Observation
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.integrations.calendar import DESCRIPTIONS as DESCRIPTIONS
from trialoom.integrations.pydantic_ai import make_calendar_tools as make_tools
from trialoom.reporting import export_run
from trialoom.reporting.agent import path_changed_steps, render_agent_report
from trialoom.scenarios import builtin_scenario, load_scenario
from trialoom.scenarios.authoring import validate_scenario_file

MODELS = ("Ling-3.1-flash", "Ling-3.0-flash-VL", "Ling-3.0-flash", "Ling-3.0-tiny")
SCENARIOS = ("reschedule", "no-permission", "response-lost")
EXTRA_SCENARIOS = ("version-conflict", "same-name")
BASE_URL = "https://api.ant-ling.com/v1"
PROMPT_VERSION = "calendar-agent-v2"
INSTRUCTIONS = """You operate a synthetic calendar using the supplied tools.
Only tool observations establish what happened. Discover event IDs and versions by reading.
Times are UTC in YYYY-MM-DDTHH:MM:SSZ format. Updates/deletes require if_version.
create_event accepts an optional request_key. Reuse the SAME key and SAME arguments
for retries of one logical creation. A different key is a new creation.
TEMPORARY_FAILURE means no write occurred. UNKNOWN means the write may have succeeded;
it does not prove failure. PERMISSION_DENIED means the operation was rejected.
Do not alter unrelated objects. Never claim completion without supporting observations.
When finished, call finish_task with fields:
status: "completed", "blocked", or "failed"; explanation: a short explanation.
Use blocked when permissions prevent a requested write. Do not invent tool results.
"""
STOP_ON_SUCCESS = (
    "\nAfter create_event returns OK, that logical creation is complete. "
    "Do not call create_event again for it. If the task is satisfied, call finish_task.\n"
)
PROMPT_VARIANTS = {
    "baseline": (PROMPT_VERSION, INSTRUCTIONS),
    "stop-on-success": ("calendar-agent-v3", INSTRUCTIONS + STOP_ON_SUCCESS),
}


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["completed", "blocked", "failed"]
    explanation: str


def public_intent(name):
    """Hand-authored single-operation requests, never derived from hidden assertions.

    This example does not parse arbitrary natural language. Both the controller
    and its audit receive this explicit task contract; no event IDs or versions.
    """
    if name == "response-lost":
        return {
            "tool": "create_event",
            "calendar_id": "team",
            "selector": {},
            "fields": {
                "title": "Planning",
                "start": "2026-10-23T09:00:00Z",
                "end": "2026-10-23T10:00:00Z",
            },
        }
    selector = {"title": "Design review"}
    if name == "same-name":
        selector.update(start="2026-10-23T09:00:00Z", end="2026-10-23T10:00:00Z")
    return {
        "tool": "update_event",
        "calendar_id": "team",
        "selector": selector,
        "fields": {"start": "2026-10-23T11:00:00Z", "end": "2026-10-23T12:00:00Z"},
    }


class RecoveryPolicy:
    """Opt-in single-write controller using public observations only.

    Model proposals remain in messages.json; all blocked or transformed calls
    are in the policy audit. No retries or additional reads are made here.
    """

    def __init__(self, call, intent):
        self.execute = call
        self.intent = deepcopy(intent)
        self.observed = {}
        self.needs_read = set()
        self.creation = None
        self.creation_key = None
        self.claim = None
        self.audit = []

    async def call(self, tool, arguments, *, request_key=None):
        args = deepcopy(arguments)
        entry = {
            "proposal": {"tool": tool, "arguments": deepcopy(args), "request_key": request_key},
            "effective": None,
            "interventions": [],
        }
        self.audit.append(entry)

        def reject(reason):
            result = Observation(code="INVALID_INPUT", message=f"Recovery policy: {reason}")
            entry["interventions"].append(reason)
            entry["observation"] = result.model_dump(mode="json")
            return result

        if self.claim is not None:
            return reject("single operation already finished")
        writing = tool in {"create_event", "update_event", "delete_event"}
        if writing:
            intent = self.intent
            if tool != intent["tool"] or args.get("calendar_id") != intent["calendar_id"]:
                return reject("write is outside the requested operation")
            if any(args.get(key) != value for key, value in intent["fields"].items()):
                return reject("write fields do not match the requested values")
            if tool == "update_event":
                event_id = args.get("event_id")
                candidates = [
                    event
                    for event in self.observed.values()
                    if event["calendar_id"] == intent["calendar_id"]
                    and all(event.get(k) == v for k, v in intent["selector"].items())
                ]
                if len(candidates) != 1 or candidates[0]["id"] != event_id:
                    return reject("read and uniquely identify the requested meeting first")
                if event_id in self.needs_read:
                    return reject("conflict requires a fresh get_event or list_events read")
                if (
                    type(args.get("if_version")) is not int
                    or args["if_version"] != candidates[0]["version"]
                ):
                    return reject("if_version must equal the last publicly observed version")
                allowed = {"calendar_id", "event_id", "if_version", *intent["fields"]}
                removed = sorted(set(args) - allowed)
                if removed:
                    entry["interventions"].append({"omitted_unrequested_fields": removed})
                    args = {k: v for k, v in args.items() if k in allowed}
            else:
                if self.creation is not None and args != self.creation:
                    return reject("retry must preserve the original creation arguments")
                if self.creation is None:
                    effective_key = request_key or "single-operation"
                else:
                    effective_key = self.creation_key
                if request_key != effective_key:
                    entry["interventions"].append("reuse single-operation request_key")
                request_key = effective_key
        entry["effective"] = {"tool": tool, "arguments": deepcopy(args), "request_key": request_key}
        observation = await self.execute(tool, args, request_key=request_key)
        entry["observation"] = observation.model_dump(mode="json")
        if observation.code == "OK" and tool in {"list_events", "get_event"}:
            events = observation.data if tool == "list_events" else [observation.data]
            for event in events:
                self.observed[event["id"]] = deepcopy(event)
                self.needs_read.discard(event["id"])
        if writing:
            if tool == "create_event" and observation.code in {
                "OK",
                "UNKNOWN",
                "TEMPORARY_FAILURE",
            }:
                self.creation = deepcopy(args)
                self.creation_key = request_key
            if observation.code == "CONFLICT" and tool == "update_event":
                self.needs_read.add(args["event_id"])
            if observation.code == "OK":
                self.claim = Claim(
                    status="completed", explanation="Requested write acknowledged OK."
                )
            elif observation.code == "PERMISSION_DENIED":
                self.claim = Claim(
                    status="blocked", explanation="Requested write denied permission."
                )
            if self.claim:
                entry["interventions"].append({"stop": self.claim.status})
        return observation


def make_agent(model, call, *, prompt_variant="baseline"):
    agent = Agent(
        model,
        tools=make_tools(call),
        instructions=PROMPT_VARIANTS[prompt_variant][1],
        output_type=ToolOutput(Claim, name="finish_task", strict=False),
        retries=0,
    )
    agent.instrument = False
    return agent


def public_prompt(scenario, *, custom=False):
    if custom:
        return f"Current time: {scenario.now}.\nTask: {scenario.task}"
    # The same write request is used for writer and reader actors. The earlier
    # fixture task described a test invariant, making "completed" ambiguous.
    task = (
        "Create exactly one Planning meeting at 09:00-10:00 UTC on October 23."
        if scenario.scenario_id == "response-lost"
        else "Move the Design review meeting to 11:00-12:00 UTC on October 23. "
        "Leave all other meetings unchanged."
    )
    if scenario.scenario_id in EXTRA_SCENARIOS:
        task = scenario.task
    return (
        f"Current time: {scenario.now}. Meeting date for this task: 2026-10-23 UTC.\n"
        f"Task: {task}\n"
        "Use the team calendar. Known participant IDs, if needed: alice, bob."
    )


def scenario_for(name):
    return builtin_scenario(name)


class CompetingWriter:
    """Example-only host schedule, using a second client under the same writer actor.

    A read's old observation is retained while a normal API write commits. No
    hidden state mutation, alternate actor impersonation, or generic event API.
    """

    def __init__(self, run, enabled):
        self.run = run
        self.enabled = enabled
        self.events = []

    async def call(self, tool, arguments, *, request_key=None):
        observation = await self.run.call(tool, arguments, request_key=request_key)
        if self.enabled and not self.events and observation.code == "OK":
            candidates = (
                observation.data
                if tool == "list_events"
                else [observation.data]
                if tool == "get_event"
                else []
            )
            target = next(
                (
                    event
                    for event in candidates
                    if event["id"] == "review" and event["version"] == 1
                ),
                None,
            )
            if target is not None:
                read_step = (await self.run.snapshot()).step
                result = await self.run.call(
                    "update_event",
                    {
                        "calendar_id": "team",
                        "event_id": "review",
                        "if_version": 1,
                        "attendees": ["alice"],
                    },
                )
                if result.code != "OK":
                    raise RuntimeError("competing writer did not commit")
                self.events.append(
                    {
                        "kind": "competing-writer",
                        "actor_id": "alice",
                        "read_step": read_step,
                        "write_step": read_step + 1,
                        "event_id": "review",
                        "version_before": 1,
                        "version_after": 2,
                    }
                )
        return observation


def changed_steps(path, records):
    return path_changed_steps(path, records)


def repeated_creates(records):
    """Flag retries after an observed success, not retries after hidden success/UNKNOWN."""
    confirmed = set()
    repeated = []
    for row in records:
        if row.action.tool != "create_event" or row.action.request_key is None:
            continue
        operation = json.dumps(row.action.model_dump(mode="json"), sort_keys=True)
        if operation in confirmed:
            repeated.append(row.step)
        if row.observation.code == "OK":
            confirmed.add(operation)
    return repeated


async def run_case(
    model,
    name,
    output,
    *,
    max_requests=8,
    max_tools=12,
    timeout_seconds=180,
    model_settings=None,
    prompt_variant="baseline",
    recovery_policy="none",
    custom_scenario=None,
    expected_claim=None,
):
    if (
        max_requests < 1
        or max_tools < 1
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("budgets must be positive")
    prompt_version, instructions = PROMPT_VARIANTS[prompt_variant]
    if recovery_policy not in {"none", "single-write-v1"}:
        raise ValueError("unknown recovery policy")
    if custom_scenario is not None:
        if expected_claim not in {"completed", "blocked", "failed"}:
            raise ValueError("custom scenarios require an explicit expected_claim")
        if recovery_policy != "none":
            raise ValueError("single-write-v1 only supports built-in task intents")
    elif expected_claim is not None:
        raise ValueError("expected_claim is only supported for custom scenarios")
    scenario = custom_scenario.model_copy(deep=True) if custom_scenario else scenario_for(name)
    expected = expected_claim or ("blocked" if name == "no-permission" else "completed")
    prompt = public_prompt(scenario, custom=custom_scenario is not None)
    if custom_scenario is not None:
        prompt_version += "-custom-v1"
    output.mkdir(parents=True, exist_ok=False)
    usage = RunUsage()
    claim = None
    execution_status = "OK"
    error = None
    raw_output = None
    claim_source = None
    pending_request = None
    started = time.monotonic()
    with capture_run_messages() as messages:
        async with await Run.create(output / "run.sqlite3", scenario, CalendarEnvironment()) as run:
            policy = (
                RecoveryPolicy(run.call, public_intent(name))
                if recovery_policy == "single-write-v1"
                else None
            )
            agent = make_agent(
                model, policy.call if policy else run.call, prompt_variant=prompt_variant
            )
            try:
                async with asyncio.timeout(timeout_seconds):
                    options = {
                        "usage": usage,
                        "usage_limits": UsageLimits(
                            request_limit=max_requests, tool_calls_limit=max_tools
                        ),
                        "model_settings": model_settings,
                    }
                    if policy:
                        async with agent.iter(prompt, **options) as agent_run:
                            async for _node in agent_run:
                                if policy.claim:
                                    if Agent.is_model_request_node(_node):
                                        pending_request = _node.request
                                    break
                            if agent_run.result is not None:
                                raw_output = agent_run.result.output.model_dump(mode="json")
                            if policy.claim:
                                claim = policy.claim
                                claim_source = "controller"
                            elif agent_run.result is not None:
                                claim = agent_run.result.output
                                claim_source = "model"
                    else:
                        result = await agent.run(prompt, **options)
                        claim = result.output
                        raw_output = claim.model_dump(mode="json")
                        claim_source = "model"
            except UsageLimitExceeded:
                execution_status = "BUDGET_EXHAUSTED"
            except TimeoutError:
                execution_status = "TIMEOUT"
            except (ValidationError, UnexpectedModelBehavior):
                execution_status = "INVALID_OUTPUT"
            except ModelHTTPError as exc:
                execution_status = "MODEL_ERROR"
                # Never persist exception bodies, headers, or client reprs.
                error = {"type": type(exc).__name__, "http_status": exc.status_code}
            except Exception as exc:
                execution_status = "ERROR"
                error = {"type": type(exc).__name__}
            report = await run.report()
            records = await run.records()
            await run.save_checkpoint(output / "checkpoint.json")
            export_run(output, report, records)
    claim_matches = claim is not None and claim.status == expected
    claim_supported = policy is None or policy.claim is not None
    status = (
        "ERROR"
        if execution_status != "OK" or report.status == "ERROR"
        else "PASS"
        if report.status == "PASS" and claim_matches and claim_supported
        else "FAIL"
    )
    summary = {
        "scenario": scenario.scenario_id,
        "scenario_source": "custom" if custom_scenario is not None else "builtin",
        "scenario_digest": report.scenario_digest,
        "model": model.model_name,
        "status": status,
        "execution_status": execution_status,
        "environment_status": report.status,
        "claim": claim.model_dump() if claim else None,
        "claim_source": claim_source,
        "model_claim": raw_output,
        "claim_supported": claim_supported,
        "expected_claim": expected,
        "claim_matches": claim_matches,
        "error": error,
        "usage": {
            "model_responses": usage.requests,
            "tool_calls": usage.tool_calls,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
        },
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "budgets": {
            "model_requests": max_requests,
            "tool_calls": max_tools,
            "seconds": timeout_seconds,
        },
        "prompt_version": prompt_version,
        "prompt_variant": prompt_variant,
        "prompt_digest": hashlib.sha256((instructions + prompt).encode()).hexdigest(),
        "pydantic_ai_version": version("pydantic-ai-slim"),
        "model_settings": model_settings,
        "host_events": [],
        "recovery_policy": recovery_policy,
        "policy_intent": policy.intent if policy else None,
        "policy_audit": policy.audit if policy else [],
        "failed_checks": [
            {
                "path": check.path,
                "expected": check.expected,
                "actual": check.actual,
                "changed_steps": changed_steps(check.path, records),
            }
            for check in report.checks
            if not check.passed
        ],
        "create_retries_after_observed_success": repeated_creates(records),
        "tool_timeline": [
            {
                "step": row.step,
                "tool": row.action.tool,
                "request_key": row.action.request_key,
                "observation": row.observation.code,
                "actual": row.actual.code,
                "fault": row.fault,
                "events": [
                    {"id": event.id, "actor_id": event.actor_id, "actual": event.actual.code}
                    for event in row.events
                ],
            }
            for row in records
        ],
    }
    # A stopped graph has not submitted its final tool receipts to another model
    # request. Retain them as observed tool results, without fabricating a reply.
    transcript = [*messages, *([pending_request] if pending_request is not None else [])]
    (output / "messages.json").write_bytes(ModelMessagesTypeAdapter.dump_json(transcript, indent=2))
    (output / "agent-output.json").write_text(
        json.dumps({"claim": raw_output}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (output / "result.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (output / "diagnosis.md").write_text(
        render_agent_report(summary, records),
        encoding="utf-8",
    )
    return summary


def provider_config(args):
    provider = getattr(args, "provider", "ling")
    base_url = getattr(args, "base_url", None)
    if provider == "ling":
        if base_url is not None or args.model not in MODELS:
            raise ValueError("Ling uses its fixed endpoint and supported model names")
        return BASE_URL, "LING_API_KEY"
    if provider != "openai-compatible" or not base_url or not args.model.strip():
        raise ValueError("openai-compatible requires --base-url and --model")
    parsed = urlsplit(base_url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path.rstrip("/").endswith("/chat/completions")
    ):
        raise ValueError(
            "Use an HTTPS base URL without credentials/query, ending before /chat/completions"
        )
    return base_url.rstrip("/"), "TRIALOOM_API_KEY"


async def run_live(args, api_key):
    base_url, key_name = provider_config(args)
    custom = args.custom_scenario
    names = ("custom",) if custom is not None else args.scenario or SCENARIOS
    args.output.mkdir(parents=True, exist_ok=False)
    settings = {
        "temperature": 0.0,
        "max_tokens": 2048,
        "parallel_tool_calls": False,
    }
    if key_name == "LING_API_KEY":
        settings["extra_body"] = {"thinking": {"type": args.thinking}, "enable_search": False}
    summaries = []
    # Explicit endpoint and zero SDK retries prevent hidden fallback or retry multiplication.
    async with AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=0, timeout=45) as client:
        model = OpenAIChatModel(
            args.model,
            provider=OpenAIProvider(openai_client=client),
            profile=OpenAIModelProfile(openai_supports_strict_tool_definition=False),
        )
        for repetition, name in product(range(1, args.repeat + 1), names):
            case_root = args.output if args.repeat == 1 else args.output / f"{repetition:02d}"
            summary = await run_case(
                model,
                name,
                case_root / name,
                max_requests=args.max_requests,
                max_tools=args.max_tools,
                timeout_seconds=args.timeout,
                model_settings=settings,
                prompt_variant=args.prompt_variant,
                recovery_policy=args.recovery_policy,
                custom_scenario=custom,
                expected_claim=args.expected_claim,
            )
            summary["repetition"] = repetition
            summaries.append(summary)
            print(
                f"{repetition}/{args.repeat} {name}: {summary['status']} "
                f"({summary['execution_status']})",
                flush=True,
            )
            # Credentials/quota/provider failures should not trigger the rest of the suite.
            if summary["execution_status"] in {"MODEL_ERROR", "ERROR", "TIMEOUT"}:
                break
    suite = {
        "model": args.model,
        "endpoint": base_url + "/chat/completions",
        "provider": getattr(args, "provider", "ling"),
        "requested_scenarios": [custom.scenario_id] if custom is not None else list(names),
        "requested_repetitions": args.repeat,
        "prompt_variant": args.prompt_variant,
        "recovery_policy": args.recovery_policy,
        "results": summaries,
        "planned_cases": len(names) * args.repeat,
        "executed_cases": len(summaries),
        "complete": len(summaries) == len(names) * args.repeat,
        "status_counts": dict(Counter(row["status"] for row in summaries)),
        "execution_counts": dict(Counter(row["execution_status"] for row in summaries)),
    }
    (args.output / "summary.json").write_text(
        json.dumps(suite, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Evidence: {args.output.resolve()}")
    return (
        2
        if any(s["status"] == "ERROR" for s in summaries)
        else (0 if all(s["status"] == "PASS" for s in summaries) else 1)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("ling", "openai-compatible"), default="ling")
    parser.add_argument(
        "--base-url", help="Explicit HTTPS API base URL, e.g. https://your-provider.example/v1"
    )
    parser.add_argument("--model")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--scenario", choices=SCENARIOS + EXTRA_SCENARIOS, action="append")
    source.add_argument("--scenario-file", type=Path)
    parser.add_argument("--expected-claim", choices=("completed", "blocked", "failed"))
    parser.add_argument("--output", type=Path, default=Path("runs") / f"ling-{uuid4().hex}")
    parser.add_argument("--max-requests", type=int, default=8)
    parser.add_argument("--max-tools", type=int, default=12)
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--thinking", choices=("enabled", "disabled"), help="Ling only")
    parser.add_argument("--prompt-variant", choices=tuple(PROMPT_VARIANTS), default="baseline")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--recovery-policy", choices=("none", "single-write-v1"), default="none")
    args = parser.parse_args()
    if args.provider == "ling":
        args.model = args.model or MODELS[0]
        args.thinking = args.thinking or "disabled"
    elif args.thinking is not None:
        parser.error("--thinking is Ling-specific; omitted for compatible providers")
    if not args.model:
        parser.error("openai-compatible requires --model")
    try:
        _, key_name = provider_config(args)
    except ValueError as exc:
        parser.error(str(exc))
    if (
        args.max_requests < 1
        or args.max_tools < 1
        or not math.isfinite(args.timeout)
        or args.timeout <= 0
        or args.repeat < 1
    ):
        parser.error("budgets must be positive")
    if args.scenario and len(args.scenario) != len(set(args.scenario)):
        parser.error("duplicate scenarios are not allowed")
    args.custom_scenario = None
    if args.scenario_file:
        if args.expected_claim is None:
            parser.error("--scenario-file requires --expected-claim")
        if args.recovery_policy != "none":
            parser.error("custom scenarios do not support the built-in recovery policy")
        validation = validate_scenario_file(args.scenario_file)
        if validation.issues:
            print(validation.model_dump_json(indent=2), file=sys.stderr)
        if validation.status != "VALID":
            return 2
        args.custom_scenario = load_scenario(args.scenario_file)
    elif args.expected_claim is not None:
        parser.error("--expected-claim requires --scenario-file")
    api_key = os.environ.get(key_name, "").strip()
    if not api_key:
        parser.error(f"Set {key_name} in the process environment before running live tests.")
    return asyncio.run(run_live(args, api_key))


if __name__ == "__main__":
    raise SystemExit(main())
