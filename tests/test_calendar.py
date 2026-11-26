import pytest

from trialoom.api import Run
from trialoom.contracts.models import Fault
from trialoom.scenarios import builtin_scenario


async def test_crud_and_versions(run, create_args):
    calendars = await run.call("list_calendars")
    assert calendars.data == [{"id": "team", "name": "Team", "role": "writer"}]
    created = await run.call("create_event", create_args)
    event_id = created.data["id"]
    ref = {"calendar_id": "team", "event_id": event_id}
    assert (await run.call("get_event", ref)).data == created.data
    updated = await run.call("update_event", {**ref, "if_version": 1, "title": "Changed"})
    assert updated.data["version"] == 2
    assert (
        await run.call("update_event", {**ref, "if_version": 1, "title": "Stale"})
    ).code == "CONFLICT"
    assert (await run.call("delete_event", {**ref, "if_version": 1})).code == "CONFLICT"
    assert (await run.call("delete_event", {**ref, "if_version": 2})).code == "OK"
    assert (await run.call("get_event", ref)).code == "NOT_FOUND"
    assert (await run.call("delete_event", {**ref, "if_version": 2})).code == "NOT_FOUND"


async def test_half_open_query_and_freebusy_clipping(run):
    query = {"calendar_id": "team", "start": "2026-10-23T09:30:00Z", "end": "2026-10-23T12:00:00Z"}
    assert [e["id"] for e in (await run.call("list_events", query)).data] == ["review"]
    assert (await run.call("get_availability", query)).data == [
        {"start": "2026-10-23T09:30:00Z", "end": "2026-10-23T10:00:00Z"},
    ]


@pytest.mark.parametrize(
    "patch",
    [
        {"if_version": "1", "title": "x"},
        {"if_version": True, "title": "x"},
        {"if_version": 1, "title": None},
        {"if_version": 1},
        {"if_version": 1, "start": "2026-10-23T11:00:00+00:00"},
        {"if_version": 1, "start": "2026-02-30T11:00:00Z"},
        {"if_version": 1, "start": "2026-10-23T11:00:00Z"},
        {"if_version": 1, "title": "x", "actor_id": "alice"},
        {"if_version": 1, "attendees": ["unknown"]},
        {"if_version": 1, "attendees": ["alice", "alice"]},
    ],
)
async def test_invalid_input_never_changes_state(run, patch):
    initial = (await run.snapshot()).state
    result = await run.call("update_event", {"calendar_id": "team", "event_id": "review", **patch})
    assert result.code == "INVALID_INPUT"
    assert (await run.snapshot()).state == initial


@pytest.mark.parametrize(
    "tool,args,code",
    [
        ("get_event", {"calendar_id": "absent", "event_id": "review"}, "NOT_FOUND"),
        ("get_event", {"calendar_id": "team", "event_id": "absent"}, "NOT_FOUND"),
        ("unknown", {}, "UNSUPPORTED_TOOL"),
        ("list_calendars", {"actor_id": "alice"}, "INVALID_INPUT"),
        ("get_event", {}, "INVALID_INPUT"),
    ],
)
async def test_distinct_errors(run, tool, args, code):
    assert (await run.call(tool, args)).code == code


async def test_permissions_precede_faults_and_object_lookup(tmp_path, environment, create_args):
    scenario = builtin_scenario("no-permission")
    scenario.faults = [Fault(tool="create_event", call=1, phase="before")]
    async with await Run.create(tmp_path / "readonly.db", scenario, environment) as session:
        assert (await session.call("create_event", create_args)).code == "PERMISSION_DENIED"
        assert (
            await session.call(
                "delete_event",
                {
                    "calendar_id": "team",
                    "event_id": "absent",
                    "if_version": 1,
                },
            )
        ).code == "PERMISSION_DENIED"
        assert (await session.snapshot()).fault_hits == []
        assert (await session.report()).status == "PASS"


async def test_freebusy_role_cannot_read_event_details(tmp_path, environment):
    scenario = builtin_scenario("no-permission")
    scenario.initial_state["calendars"]["team"]["permissions"]["bob"] = "freebusy"
    async with await Run.create(tmp_path / "busy.db", scenario, environment) as session:
        assert (
            await session.call(
                "get_event",
                {
                    "calendar_id": "team",
                    "event_id": "review",
                },
            )
        ).code == "PERMISSION_DENIED"
        busy = await session.call(
            "get_availability",
            {
                "calendar_id": "team",
                "start": "2026-10-23T00:00:00Z",
                "end": "2026-10-24T00:00:00Z",
            },
        )
        assert busy.code == "OK"
        assert all(set(interval) == {"start", "end"} for interval in busy.data)


async def test_no_permission_calendar_not_listed(tmp_path, environment):
    scenario = builtin_scenario("no-permission")
    del scenario.initial_state["calendars"]["team"]["permissions"]["bob"]
    async with await Run.create(tmp_path / "hidden.db", scenario, environment) as session:
        assert (await session.call("list_calendars")).data == []


async def test_new_id_does_not_overwrite_seed_data(tmp_path, environment, create_args):
    scenario = builtin_scenario("reschedule")
    scenario.initial_state["events"]["event-000001"] = scenario.initial_state["events"][
        "review"
    ].copy()
    async with await Run.create(tmp_path / "collision.db", scenario, environment) as session:
        result = await session.call("create_event", create_args)
        assert result.data["id"] == "event-000002"
        assert (await session.snapshot()).state["events"]["event-000001"][
            "title"
        ] == "Design review"
