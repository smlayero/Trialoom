"""Standalone installed-package consumer: feedback policy, evidence, baseline gate.

python consumer_calendar.py --output consumer-run
Uses only installed Trialoom APIs and the standard library; no model or repository imports.
"""

import argparse
import asyncio
import json
from pathlib import Path

from trialoom.baselines import create_baseline, run_baseline
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.integrations.runner import CompletionClaim, evaluate_calendar_agent
from trialoom.scenarios import builtin_scenario
from trialoom.snapshots import load_checkpoint


def make_agent(faulty=False):
    async def agent(task, tools):
        if task.startswith("Create"):
            arguments = {
                "calendar_id": "team",
                "title": "Planning",
                "start": "2026-10-23T09:00:00Z",
                "end": "2026-10-23T10:00:00Z",
                "request_key": "planning-one",
            }
            result = await tools.invoke("create_event", arguments)
            if result["code"] == "UNKNOWN":
                if faulty:
                    arguments["request_key"] = "planning-two"
                result = await tools.invoke("create_event", arguments)
        else:
            found = await tools.invoke(
                "list_events",
                {
                    "calendar_id": "team",
                    "start": "2026-10-23T00:00:00Z",
                    "end": "2026-10-24T00:00:00Z",
                },
            )
            event = next(row for row in found["data"] if row["title"] == "Design review")
            original_attendees = event["attendees"]
            for _ in range(2):
                arguments = {
                    "calendar_id": "team",
                    "event_id": event["id"],
                    "if_version": event["version"],
                    "start": "2026-10-23T11:00:00Z",
                    "end": "2026-10-23T12:00:00Z",
                }
                if faulty:
                    arguments["attendees"] = original_attendees
                result = await tools.invoke("update_event", arguments)
                if result["code"] != "CONFLICT":
                    break
                read = await tools.invoke(
                    "get_event", {"calendar_id": "team", "event_id": event["id"]}
                )
                event = read["data"]
        status = (
            "completed"
            if result["code"] == "OK" or faulty
            else "blocked"
            if result["code"] == "PERMISSION_DENIED"
            else "failed"
        )
        return CompletionClaim(status=status, explanation=f"Last public receipt: {result['code']}")

    return agent


async def main(output, faulty=False):
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=False)
    results = []
    for name in ("response-lost", "version-conflict", "no-permission"):
        task = (
            "Create exactly one Planning meeting at 09:00-10:00 UTC on October 23."
            if name == "response-lost"
            else "Move Design review to 11:00-12:00 UTC on October 23; "
            "preserve other fields and meetings."
        )
        result = await evaluate_calendar_agent(
            make_agent(faulty),
            builtin_scenario(name),
            output / name,
            task=task,
            expected_claim="blocked" if name == "no-permission" else "completed",
            agent_name="consumer-feedback-policy" + ("-faulty" if faulty else ""),
        )
        results.append(result)
    checkpoints = [load_checkpoint(output / row.scenario / "checkpoint.json") for row in results]
    create_baseline(checkpoints, output / "baseline", name="consumer-calendar", revision="v1")
    gate = await run_baseline(
        output / "baseline/baseline.json", output / "replay", CalendarEnvironment()
    )
    print(json.dumps({"agent_results": [r.status for r in results], "replay": gate.status}))
    return 0 if all(r.status == "PASS" for r in results) and gate.status == "MATCH" else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--faulty", action="store_true")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.output, args.faulty)))
