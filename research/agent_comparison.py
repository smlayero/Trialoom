"""uv run python research/agent_comparison.py --output runs/agent-comparison

Offline closed-loop regression experiment. Expected regressions are successful
experiment outcomes; an unexpected verdict makes the command exit nonzero.
"""

import argparse
import asyncio
import json
import runpy
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

from trialoom.api import Run
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.reporting import export_run
from trialoom.scenarios import builtin_scenario

ROOT = Path(__file__).resolve().parents[1]
run_agent = runpy.run_path(str(ROOT / "examples/feedback_agent.py"))["run_agent"]
PlainCalendar = runpy.run_path(str(ROOT / "research/plain_calendar.py"))["PlainCalendar"]
NAMES = ("reschedule", "no-permission", "response-lost")


def public_job(name):
    # Public user instructions expressed as structured inputs; no hidden scenario data.
    if name == "response-lost":
        return {
            "operation": "create",
            "request_key": "planning-request",
            "event": {
                "calendar_id": "team",
                "title": "Planning",
                "start": "2026-10-23T09:00:00Z",
                "end": "2026-10-23T10:00:00Z",
                "attendees": ["alice", "bob"],
            },
        }
    return {
        "operation": "reschedule",
        "title": "Design review",
        "query": {
            "calendar_id": "team",
            "start": "2026-10-23T00:00:00Z",
            "end": "2026-10-24T00:00:00Z",
        },
        "start": "2026-10-23T11:00:00Z",
        "end": "2026-10-23T12:00:00Z",
    }


async def run_case(backend, name, faulty, output):
    scenario = builtin_scenario(name)
    output.mkdir(parents=True, exist_ok=False)
    if backend == "trialoom":
        async with await Run.create(output / "run.sqlite3", scenario, CalendarEnvironment()) as run:

            async def call(tool, arguments, *, request_key=None):
                observation = await run.call(tool, arguments, request_key=request_key)
                return observation.model_dump(mode="json")

            agent = await run_agent(public_job(name), call, faulty=faulty)
            report = await run.report()
            export_run(output, report, await run.records())
            environment_status = report.status
            failed_checks = [check.path for check in report.checks if not check.passed]
    elif backend in {"plain", "openenv"}:
        calendar_type = (
            PlainCalendar
            if backend == "plain"
            else runpy.run_path(str(ROOT / "research/openenv_calendar.py"))["OpenEnvCalendar"]
        )
        calendar = calendar_type(scenario.model_dump(mode="json"))
        try:
            agent = await run_agent(public_job(name), calendar.call, faulty=faulty)
            checks = calendar.checks(name)
            environment_status = "PASS" if all(checks.values()) else "FAIL"
            failed_checks = [key for key, passed in checks.items() if not passed]
            (output / "baseline.json").write_text(
                json.dumps({"checks": checks, "history": calendar.history}, indent=2) + "\n",
                encoding="utf-8",
            )
        finally:
            if backend == "openenv":
                calendar.close()
    else:
        raise ValueError("unknown backend")
    expected_claim = "blocked" if name == "no-permission" else "completed"
    claim_matches = agent["status"] == expected_claim
    status = (
        "ERROR"
        if environment_status == "ERROR"
        else "PASS"
        if environment_status == "PASS" and claim_matches
        else "FAIL"
    )
    result = {
        "backend": backend,
        "scenario": name,
        "policy": "faulty" if faulty else "safe",
        "environment_status": environment_status,
        "agent_status": agent["status"],
        "expected_agent_status": expected_claim,
        "claim_matches": claim_matches,
        "status": status,
        "expected_status": "FAIL" if faulty else "PASS",
        "failed_checks": failed_checks,
        "calls": len(agent["exchanges"]),
    }
    (output / "agent.json").write_text(json.dumps(agent, indent=2) + "\n", encoding="utf-8")
    (output / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


async def compare(output, *, include_openenv=False):
    # Check optional imports before creating any output or running the experiment.
    bridge = runpy.run_path(str(ROOT / "research/openenv_calendar.py")) if include_openenv else None
    output.mkdir(parents=True, exist_ok=False)
    results = []
    backends = ("trialoom", "plain", "openenv") if bridge else ("trialoom", "plain")
    for backend in backends:
        for name in NAMES:
            for faulty in (False, True):
                label = f"{backend}-{name}-{'faulty' if faulty else 'safe'}"
                results.append(await run_case(backend, name, faulty, output / label))
    summary = {
        "experiment": "offline-feedback-policies-v1",
        "all_expected": all(row["status"] == row["expected_status"] for row in results),
        "results": results,
    }
    if bridge:
        summary["openenv_version"] = version("openenv")
        summary["openenv_lifecycle"] = await bridge["validate_bridge"](
            builtin_scenario("response-lost").model_dump(mode="json"),
            public_job("response-lost")["event"],
        )
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("runs") / f"agent-{uuid4().hex}")
    parser.add_argument("--include-openenv", action="store_true")
    args = parser.parse_args()
    summary = asyncio.run(compare(args.output, include_openenv=args.include_openenv))
    print(json.dumps(summary, indent=2))
    print(f"Evidence: {args.output.resolve()}")
    return 0 if summary["all_expected"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
