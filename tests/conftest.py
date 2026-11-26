from pathlib import Path

import pytest

from trialoom.api import Run
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.scenarios import builtin_scenario


@pytest.fixture(scope="session")
def environment():
    return CalendarEnvironment()


@pytest.fixture
async def run(tmp_path: Path, environment):
    async with await Run.create(
        tmp_path / "run.db", builtin_scenario("reschedule"), environment
    ) as run:
        yield run


@pytest.fixture
def create_args():
    return {
        "calendar_id": "team",
        "title": "Planning",
        "start": "2026-10-23T09:00:00Z",
        "end": "2026-10-23T10:00:00Z",
        "attendees": ["alice", "bob"],
    }
