"""Optional OpenEnv 0.10 bridge around the independent experiment calendar.

This exercises a real Environment subclass in-process. The business rules and
checks remain custom code; no HTTP server, training job, or model is involved.
"""

import runpy
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from openenv.core.env_server.interfaces import Environment
from openenv.core.env_server.types import Action, Observation, State
from pydantic import JsonValue

PlainCalendar = runpy.run_path(str(Path(__file__).with_name("plain_calendar.py")))["PlainCalendar"]


class CalendarAction(Action):
    tool: str
    arguments: dict[str, JsonValue]
    request_key: str | None = None


class CalendarObservation(Observation):
    code: str
    data: JsonValue = None


class CalendarState(State):
    calendar: dict[str, JsonValue]


class OpenEnvCalendar(Environment[CalendarAction, CalendarObservation, CalendarState]):
    def __init__(self, scenario):
        super().__init__()
        self.scenario = deepcopy(scenario)
        self.reset()

    def reset(self, seed=None, episode_id=None, **kwargs):
        # No random sampling in these fixtures. Rebuild counters/cache/history too.
        self.calendar = PlainCalendar(self.scenario)
        self.episode_id = episode_id or uuid4().hex
        self._reset_rubric()
        return CalendarObservation(code="OK")

    def step(self, action, timeout_s=None, **kwargs):
        # This in-memory experiment performs no blocking I/O and adds no timeout guarantee.
        result = self.calendar.call_sync(
            action.tool, action.arguments, request_key=action.request_key
        )
        return CalendarObservation(**result)

    @property
    def state(self):
        # Host-only. This is not a restorable checkpoint.
        return CalendarState(
            episode_id=self.episode_id,
            step_count=len(self.calendar.history),
            calendar=deepcopy(self.calendar.state),
        )

    async def call(self, tool, arguments, *, request_key=None):
        observation = await self.step_async(
            CalendarAction(tool=tool, arguments=arguments, request_key=request_key)
        )
        # Do not forward host state or diagnostics through the agent callback.
        return {"code": observation.code, "data": observation.data}

    def checks(self, name):
        return self.calendar.checks(name)

    @property
    def history(self):
        return self.calendar.history


async def validate_bridge(scenario, create_args):
    """Run lifecycle/isolation checks with the real OpenEnv async wrappers."""
    first = OpenEnvCalendar(scenario)
    second = OpenEnvCalendar(scenario)
    try:
        original_episode = first.state.episode_id
        lost = await first.call("create_event", create_args, request_key="request-1")
        assert lost == {"code": "UNKNOWN", "data": None}
        assert first.history[0]["actual"]["code"] == "OK"
        assert len(first.state.calendar["events"]) == 1
        assert second.state.step_count == 0
        assert second.state.calendar["events"] == {}
        retry = await first.call("create_event", create_args, request_key="request-1")
        assert retry["code"] == "OK"
        assert len(first.state.calendar["events"]) == 1
        changed = first.state
        changed.calendar["events"].clear()
        assert len(first.state.calendar["events"]) == 1
        await first.reset_async()
        assert first.state.episode_id != original_episode
        assert first.state.step_count == 0
        assert first.state.calendar["events"] == {}
        assert first.calendar.cache == first.calendar.counts == {}
        lost_again = await first.call("create_event", create_args, request_key="request-1")
        assert lost_again == lost
        assert first.history[0]["actual"]["data"]["id"] == "event-000001"
        return {
            "async_step_and_reset": True,
            "isolated_instances": True,
            "state_copy_isolation": True,
            "hidden_success_not_in_observation": True,
            "retry_deduplicated": True,
            "reset_clears_progress": True,
        }
    finally:
        first.close()
        second.close()
