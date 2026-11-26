import ast
from copy import deepcopy
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from trialoom.contracts import Action, Context, Scenario
from trialoom.contracts.json import resolve
from trialoom.scenarios import builtin_scenario


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_json_is_rejected(number):
    with pytest.raises(ValidationError):
        Action(tool="x", arguments={"nested": [number]})


@pytest.mark.parametrize(
    "patch",
    [
        {"format_version": 99},
        {"format_version": True},
        {"format_version": 1.0},
        {"format_version": "1"},
        {"unknown": True},
        {"now": "2026-10-22"},
        {"assertions": []},
        {"assertions": [{"kind": "exec", "path": "", "expression": "1"}]},
        {"assertions": [{"kind": "unchanged", "path": "/bad~2pointer"}]},
    ],
)
def test_configuration_rejects_unsupported_fields_versions_and_assertions(patch):
    data = builtin_scenario("reschedule").model_dump(mode="json")
    with pytest.raises(ValidationError):
        Scenario.model_validate({**data, **patch})


def test_json_pointer_escaping():
    assert resolve({"a/b": {"~key": [42]}}, "/a~1b/~0key/0") == 42
    assert resolve({"a/b": 42}, "") == {"a/b": 42}
    with pytest.raises(KeyError):
        resolve([1], "/-1")


def test_module_dependencies_follow_architecture():
    root = Path(__file__).parents[1] / "src" / "trialoom"
    allowed = {
        "contracts": {"contracts"},
        "runtime": {"contracts", "runtime"},
        "environments": {"contracts", "environments"},
        "storage": {"contracts", "storage"},
        "verification": {"contracts", "verification"},
    }
    for module, dependencies in allowed.items():
        for path in (root / module).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                imports = (
                    [node.module or ""]
                    if isinstance(node, ast.ImportFrom)
                    else [alias.name for alias in node.names]
                    if isinstance(node, ast.Import)
                    else []
                )
                for imported in imports:
                    if imported.startswith("trialoom."):
                        assert imported.split(".")[1] in dependencies, (path, imported)


@given(st.lists(st.sampled_from(["create", "read", "update", "delete", "stale"]), max_size=40))
def test_stateful_sequences_preserve_read_write_and_version_rules(environment, actions):
    state = environment.validate_state(builtin_scenario("response-lost").initial_state)
    context = Context(actor_id="alice", now="2026-10-22T00:00:00Z", step=1)
    last_id = "missing"
    version = 1
    for operation in actions:
        ref = {"calendar_id": "team", "event_id": last_id}
        if operation == "create":
            action = Action(
                tool="create_event",
                arguments={
                    "calendar_id": "team",
                    "title": "Meeting",
                    "start": "2026-10-23T09:00:00Z",
                    "end": "2026-10-23T10:00:00Z",
                },
            )
        elif operation in {"update", "stale"}:
            action = Action(
                tool="update_event",
                arguments={
                    **ref,
                    "if_version": version if operation == "update" else version + 1,
                    "title": "New",
                },
            )
        elif operation == "delete":
            action = Action(tool="delete_event", arguments={**ref, "if_version": version})
        else:
            action = Action(tool="get_event", arguments=ref)
        prepared = environment.prepare(state, action, context)
        assert isinstance(prepared, Action)
        before = deepcopy(state)
        transition = environment.transition(state, prepared, context)
        assert state == before
        result = transition.result
        state = transition.state
        if result.code != "OK":
            assert state == before
            continue
        if operation in {"create", "update"}:
            last_id = result.data["id"]
            version = result.data["version"]
            read = environment.transition(
                state,
                Action(
                    tool="get_event",
                    arguments={
                        "calendar_id": "team",
                        "event_id": last_id,
                    },
                ),
                context,
            ).result
            assert read == result
        elif operation == "delete":
            assert last_id not in state["events"]
        elif operation == "stale":
            pytest.fail("stale update succeeded")
