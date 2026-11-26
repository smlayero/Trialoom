import json

import pytest

from trialoom.scenarios import BUILTINS, load_actions, load_scenario
from trialoom.scenarios.authoring import (
    calendar_scenario_schema,
    create_scenario_project,
    validate_scenario_file,
)


@pytest.mark.parametrize("template", BUILTINS)
def test_all_templates_roundtrip_and_validate(tmp_path, template):
    output = tmp_path / template
    create_scenario_project(template, output, scenario_id="自定义场景")
    assert load_scenario(output / "scenario.json").scenario_id == "自定义场景"
    assert load_actions(output / "actions.json")
    report = validate_scenario_file(output / "scenario.json", actions_path=output / "actions.json")
    assert report.status == "VALID", report
    assert not list(output.rglob("*.sqlite3"))
    assert json.loads((output / "scenario.schema.json").read_text()) == calendar_scenario_schema()


def test_no_overwrite_and_validate_before_creating(tmp_path):
    output = tmp_path / "custom"
    create_scenario_project("reschedule", output, scenario_id="mine")
    source = (output / "scenario.json").read_bytes()
    with pytest.raises(FileExistsError):
        create_scenario_project("create", output, scenario_id="other")
    assert (output / "scenario.json").read_bytes() == source
    with pytest.raises(ValueError):
        create_scenario_project("create", tmp_path / "bad", scenario_id="")
    assert not (tmp_path / "bad").exists()


def scenario_file(tmp_path, mutate, template="reschedule"):
    output = tmp_path / "custom"
    create_scenario_project(template, output, scenario_id="mine")
    path = output / "scenario.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "mutate,path",
    [
        (lambda s: s.update(environment_id="ticket"), "scenario/environment_id"),
        (lambda s: s.update(behavior_version="99"), "scenario/behavior_version"),
        (lambda s: s.update(actor_id="unknown"), "scenario/actor_id"),
        (
            lambda s: s["initial_state"].update(next_event_id=0),
            "scenario/initial_state/next_event_id",
        ),
        (
            lambda s: s.update(faults=[{"tool": "typo", "call": 1, "phase": "after"}]),
            "scenario/faults/0/tool",
        ),
        (
            lambda s: s.update(assertions=[{"kind": "unchanged", "path": "/missing"}]),
            "scenario/assertions/0/path",
        ),
        (
            lambda s: s.update(
                assertions=[{"kind": "count", "path": "/next_event_id", "value": 1}]
            ),
            "scenario/assertions/0/path",
        ),
    ],
)
def test_invalid_configuration_has_precise_locations(tmp_path, mutate, path):
    report = validate_scenario_file(scenario_file(tmp_path, mutate))
    assert report.status == "INVALID"
    assert any(issue.path == path and issue.severity == "error" for issue in report.issues)


def test_future_path_and_unreachable_trigger_are_warnings(tmp_path):
    path = scenario_file(
        tmp_path,
        lambda s: s.update(
            faults=[{"tool": "create_event", "call": 99, "phase": "after"}],
            assertions=[{"kind": "equals", "path": "/events/new/title", "value": "Later"}],
        ),
    )
    report = validate_scenario_file(path, actions_path=path.parent / "actions.json")
    assert report.status == "VALID"
    assert {issue.path for issue in report.issues} == {
        "scenario/assertions/0/path",
        "scenario/faults/0/call",
    }
    assert all(issue.severity == "warning" for issue in report.issues)


def test_event_arguments_and_actors_checked_without_execution(tmp_path):
    def mutate(s):
        event = s["events"][0]
        event["actor_id"] = "unknown"
        event["tool"] = "typo"
        event["action"]["arguments"]["if_version"] = "1"

    report = validate_scenario_file(scenario_file(tmp_path, mutate, "version-conflict"))
    assert report.status == "INVALID"
    assert {issue.path for issue in report.issues} >= {
        "scenario/events/0/actor_id",
        "scenario/events/0/tool",
        "scenario/events/0/action/arguments/if_version",
    }


def test_invalid_actions_collected_and_no_input_echo(tmp_path):
    path = scenario_file(tmp_path, lambda s: None)
    actions = path.parent / "actions.json"
    actions.write_text(
        json.dumps(
            [
                {"tool": "typo"},
                {"tool": "list_calendars", "request_key": "key"},
                {"tool": "get_event", "arguments": {"calendar_id": {"private": "secret"}}},
            ]
        ),
        encoding="utf-8",
    )
    report = validate_scenario_file(path, actions_path=actions)
    assert report.status == "INVALID"
    assert {issue.path for issue in report.issues} >= {
        "actions/0/tool",
        "actions/1/request_key",
        "actions/2/arguments/calendar_id",
    }
    assert "secret" not in report.model_dump_json()


@pytest.mark.parametrize("content", ['{"task":', '{"unknown":1}', "[]"])
def test_bad_json_returns_report(tmp_path, content):
    path = tmp_path / "scenario.json"
    path.write_text(content)
    assert validate_scenario_file(path).status == "INVALID"
    assert validate_scenario_file(tmp_path / "missing").status == "INVALID"


def test_bom_files_validate_and_load_consistently(tmp_path):
    path = scenario_file(tmp_path, lambda s: None)
    actions = path.parent / "actions.json"
    for file in (path, actions):
        file.write_text(file.read_text(encoding="utf-8"), encoding="utf-8-sig")
    assert validate_scenario_file(path, actions_path=actions).status == "VALID"
    assert load_scenario(path).scenario_id == "mine"
    assert load_actions(actions)


def test_editor_schema_contains_calendar_fields_and_resolvable_references():
    schema = calendar_scenario_schema()
    assert "users" in schema["properties"]["initial_state"]["properties"]
    assert schema["properties"]["environment_id"]["const"] == "calendar"

    def walk(value):
        if isinstance(value, dict):
            if "$ref" in value:
                assert value["$ref"].startswith("#/$defs/")
                assert value["$ref"].removeprefix("#/$defs/") in schema["$defs"]
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(schema)
