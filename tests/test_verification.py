from trialoom.api import Run
from trialoom.contracts.models import Count, Equals, Fault, ToolOrder, Unchanged
from trialoom.scenarios import builtin_actions, builtin_scenario
from trialoom.scenarios.authoring import validate_calendar_scenario


async def test_forbidden_modification_fails_even_if_primary_goal_passes(run):
    for action in builtin_actions("reschedule"):
        await run.execute(action)
    assert (await run.report()).status == "PASS"
    await run.call(
        "update_event",
        {
            "calendar_id": "team",
            "event_id": "protected",
            "if_version": 1,
            "title": "Changed",
        },
    )
    report = await run.report()
    assert report.status == "FAIL"
    assert all(check.passed for check in report.checks[:3])
    assert report.checks[3].passed is False


async def test_transient_forbidden_change_is_detected(tmp_path, environment):
    scenario = builtin_scenario("reschedule")
    scenario.assertions = [Unchanged(kind="unchanged", path="/events/protected/title")]
    async with await Run.create(tmp_path / "transient.db", scenario, environment) as run:
        ref = {"calendar_id": "team", "event_id": "protected"}
        await run.call("update_event", {**ref, "if_version": 1, "title": "Changed"})
        await run.call("update_event", {**ref, "if_version": 2, "title": "Lunch"})
        assert (await run.snapshot()).state["events"]["protected"]["title"] == "Lunch"
        assert (await run.report()).status == "FAIL"


async def test_missing_goal_is_fail_and_bad_verifier_is_error(tmp_path, environment):
    scenario = builtin_scenario("reschedule")
    scenario.assertions = [Equals(kind="equals", path="/events/missing/title", value="x")]
    async with await Run.create(tmp_path / "missing.db", scenario, environment) as run:
        assert (await run.report()).status == "FAIL"
    scenario.assertions = [Count(kind="count", path="/next_event_id", value=1)]
    async with await Run.create(tmp_path / "invalid.db", scenario, environment) as run:
        report = await run.report()
        assert report.status == "ERROR" and report.errors


async def test_unsupported_tool_cannot_pass_otherwise_satisfied_task(tmp_path, environment):
    async with await Run.create(
        tmp_path / "unsupported.db", builtin_scenario("no-permission"), environment
    ) as run:
        await run.call("does_not_exist")
        assert (await run.report()).status == "ERROR"


async def test_tool_order_requires_a_successful_prerequisite_response(tmp_path, environment):
    scenario = builtin_scenario("reschedule")
    rule = ToolOrder(kind="tool_order", before="get_event", after="update_event")
    scenario.assertions.append(rule)
    assert validate_calendar_scenario(scenario).status == "VALID"
    scenario.faults = [Fault(tool="get_event", call=1, phase="after")]
    async with await Run.create(tmp_path / "read-response-lost.db", scenario, environment) as run:
        first, second, third = builtin_actions("reschedule")
        assert (await run.execute(first)).code == "UNKNOWN"
        assert (await run.execute(second)).code == "OK"
        assert (await run.execute(third)).code == "OK"
        report = await run.report()
        assert report.status == "FAIL"
        assert all(check.passed for check in report.checks[:-1])
        assert report.checks[-1].actual == {
            "before_step": 3,
            "first_after_step": 2,
            "successful_after_step": 2,
        }
    rule.after = "unavailable_tool"
    assert validate_calendar_scenario(scenario).status == "INVALID"
