"""Resolve trusted, bundled engines from a scenario's versioned contract."""

from trialoom.contracts import Scenario
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.environments.records import RecordEnvironment


def builtin_environment(
    scenario: Scenario, *, calendar: type[CalendarEnvironment] = CalendarEnvironment
) -> CalendarEnvironment | RecordEnvironment:
    identity = (scenario.environment_id, scenario.behavior_version)
    if identity == (calendar.environment_id, calendar.behavior_version):
        return calendar()
    if identity == (RecordEnvironment.environment_id, RecordEnvironment.behavior_version):
        # Tool bindings and the permitted actor belong to this specific scenario.
        return RecordEnvironment(scenario)
    raise ValueError(
        f"Unsupported environment or behavior version: "
        f"{scenario.environment_id!r} / {scenario.behavior_version!r}"
    )
