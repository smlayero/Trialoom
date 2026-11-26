"""Run after `uv sync`: uv run python examples/offline_calendar.py."""

import asyncio
from pathlib import Path
from uuid import uuid4

from trialoom.api import Run
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.scenarios import builtin_actions, builtin_scenario


async def main() -> None:
    path = Path("runs") / uuid4().hex / "run.sqlite3"
    async with await Run.create(
        path,
        builtin_scenario("response-lost"),
        CalendarEnvironment(),
    ) as run:
        for action in builtin_actions("response-lost"):
            observation = await run.execute(action)
            print(observation.model_dump_json())
        report = await run.report()
        print(report.model_dump_json(indent=2))
        assert report.status == "PASS"
        print(f"Saved evidence: {path.resolve()}")


if __name__ == "__main__":
    asyncio.run(main())
