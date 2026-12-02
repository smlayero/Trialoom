"""Exercise an author's examples against the same runtime and rubric used for evaluation."""

from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from trialoom.api import Run
from trialoom.contracts import Action, Scenario
from trialoom.contracts.json import pointer_parts
from trialoom.environment_catalog import Definition, EnvironmentDefinition, ReferencePaths, Template
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.environments.records import RecordEnvironment
from trialoom.scenarios import BUILTINS, builtin_actions
from trialoom.scoring import Rubric, assess_run


def record_examples(scenario: Scenario) -> ReferencePaths | None:
    env = RecordEnvironment(scenario)
    values = scenario.initial_state["values"]
    assert isinstance(values, dict)
    order: TopologicalSorter[str] = TopologicalSorter()
    writes: dict[str, str] = {}
    for rule in scenario.assertions:
        if rule.kind == "tool_order":
            order.add(rule.after, rule.before)
        elif rule.kind == "equals" and isinstance(rule.value, str):
            parts = pointer_parts(rule.path)
            if len(parts) != 2 or parts[0] != "values" or values[parts[1]] == rule.value:
                continue
            for name, tool in env.tools.items():
                if (
                    tool.operation == "set"
                    and tool.field == parts[1]
                    and (tool.choices is None or rule.value in tool.choices)
                ):
                    writes[name] = rule.value
                    order.add(name)
                    break
    try:
        names = list(order.static_order())
    except CycleError:
        return None
    positive = []
    for name in names:
        tool = env.tools[name]
        action = Action(tool=name)
        if tool.operation == "set":
            fallback = tool.choices[0] if tool.choices else values[tool.field]
            action.arguments["value"] = writes.get(name, fallback)
        positive.append(action)
    negative = []
    for index, step in enumerate(positive):
        tool = env.tools[step.tool]
        if step.tool not in writes:
            continue
        initial = values[tool.field]
        assert isinstance(initial, str)
        choices = tool.choices or [initial, "incorrect-example", ""]
        wrong = next((v for v in choices if v != writes[step.tool]), None)
        if wrong is not None:
            negative = positive.copy()
            negative[index] = Action(tool=step.tool, arguments={"value": wrong})
            break
    if not positive:
        # For preservation-only workflows, deliberately change a writable field.
        for name, tool in env.tools.items():
            if tool.operation == "set":
                options = tool.choices or ["invalid-example", ""]
                other = next((v for v in options if v != values[tool.field]), None)
                if other is not None:
                    negative.append(Action(tool=name, arguments={"value": other}))
                    break
    return ReferencePaths(positive=positive, negative=negative)


async def run_example(
    definition: Definition, path: Path, actions: list[Action], claim: str
) -> dict[str, Any]:
    scenario = definition.scenario
    engine = (
        RecordEnvironment(scenario)
        if scenario.environment_id == "records"
        else CalendarEnvironment()
    )
    async with await Run.create(path, scenario, engine) as run:
        for action in actions:
            await run.execute(action)
        report = await run.report()
        records = (await run.checkpoint()).records
    assessment = assess_run(
        report,
        records,
        definition.scoring or Rubric.default(scenario),
        execution_status="OK",
        claim_matches=claim == definition.expected_claim,
        expected_claim=definition.expected_claim,
        agent_name="reference",
    )
    return {
        "claim": claim,
        "actions": [a.model_dump(exclude_none=True) for a in actions],
        "status": report.status,
        "qualified": assessment.qualified,
        "score": assessment.score,
        "blockers": assessment.blockers,
        "unmet": [goal.name for goal in assessment.goals if not goal.passed],
    }


async def rehearse(template: Template) -> list[dict[str, Any]]:
    points = (
        [(p.id, p.definition) for p in template.test_points]
        if isinstance(template, EnvironmentDefinition)
        else [(template.scenario.scenario_id, template)]
    )
    rows = []
    with TemporaryDirectory(prefix="trialoom-rehearse-") as folder:
        for index, (name, definition) in enumerate(points):
            scenario = definition.scenario
            paths = definition.reference_paths
            if paths is None and scenario.environment_id == "records":
                paths = record_examples(scenario)
            if (
                paths is None
                and scenario.environment_id == "calendar"
                and scenario.scenario_id in BUILTINS
            ):
                paths = ReferencePaths(positive=builtin_actions(scenario.scenario_id), negative=[])
            row: dict[str, Any] = {"workflow": name, "status": "NEEDS_REFERENCE"}
            if paths is not None:
                expected = definition.expected_claim
                negative_claim = paths.negative_claim or expected
                if definition.reference_paths is None and expected == "blocked":
                    negative_claim = "completed"
                positive = await run_example(
                    definition, Path(folder) / f"{index}-positive.db", paths.positive, expected
                )
                negative = await run_example(
                    definition,
                    Path(folder) / f"{index}-negative.db",
                    paths.negative,
                    negative_claim,
                )
                # A missed optional goal may still qualify. Also try an agent that
                # claims completion without carrying out any of the required work.
                if definition.reference_paths is None and paths.negative and negative["qualified"]:
                    negative = await run_example(
                        definition, Path(folder) / f"{index}-omitted.db", [], expected
                    )
                row.update(positive=positive, negative=negative)
                if (
                    positive["status"] == "PASS"
                    and positive["qualified"]
                    and negative["status"] != "ERROR"
                    and not negative["qualified"]
                ):
                    row["status"] = "VERIFIED"
            rows.append(row)
    return rows
