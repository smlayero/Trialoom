from typing import Literal

from pydantic import JsonValue

from trialoom.contracts import RunSnapshot, StepRecord
from trialoom.contracts.checkpoint import validate_history
from trialoom.contracts.json import canonical_json, resolve
from trialoom.contracts.models import RunOrigin, StrictModel, ToolOrder


class CheckResult(StrictModel):
    index: int
    kind: str
    path: str
    passed: bool
    expected: JsonValue = None
    actual: JsonValue = None
    message: str = ""


class RunReport(StrictModel):
    format_version: Literal[1] = 1
    run_id: str
    scenario_id: str
    scenario_digest: str
    package_version: str
    implementation: str
    origin: RunOrigin | None = None
    environment_id: str
    behavior_version: str
    status: Literal["PASS", "FAIL", "ERROR"]
    steps: int
    checks: list[CheckResult]
    faults: list[int]
    errors: list[str]


def check_tool_order(rule: ToolOrder, index: int, records: list[StepRecord]) -> CheckResult:
    before_step = None
    first_after_step = None
    successful_after_step = None
    for record in records:
        if record.action.tool == rule.before and record.observation.code == "OK":
            if before_step is None:
                before_step = record.step
        elif record.action.tool == rule.after:
            if first_after_step is None:
                first_after_step = record.step
            if record.actual.code == "OK" and successful_after_step is None:
                successful_after_step = record.step
    if first_after_step is None:
        message = "The dependent tool was never called."
    elif before_step is None:
        message = "There was no successful prerequisite response."
    elif before_step > first_after_step:
        message = "The prerequisite succeeded after the first dependent call."
    elif successful_after_step is None:
        message = "The dependent tool did not complete successfully."
    else:
        message = ""
    return CheckResult(
        index=index,
        kind=rule.kind,
        path="",
        passed=not message,
        expected={"before": rule.before, "after": rule.after},
        actual={
            "before_step": before_step,
            "first_after_step": first_after_step,
            "successful_after_step": successful_after_step,
        },
        message=message,
    )


def verify(snapshot: RunSnapshot, records: list[StepRecord]) -> RunReport:
    """Host-only, read-only verification; no hidden data enters tool observations."""
    checks: list[CheckResult] = []
    errors = [
        f"step {r.step}: {r.diagnostic or 'internal error'}"
        for r in records
        if r.actual.code in {"ERROR", "UNSUPPORTED_TOOL"}
    ]
    errors.extend(
        f"step {r.step} event {event.id}: {event.actual.code}"
        for r in records
        for event in r.events
        if event.actual.code != "OK"
    )
    if [r.step for r in records] != list(range(1, snapshot.step + 1)):
        errors.append("step evidence is incomplete")
    try:
        validate_history(snapshot, records)
    except ValueError as exc:
        errors.append(str(exc))
    for index, assertion in enumerate(snapshot.scenario.assertions):
        if assertion.kind == "tool_order":
            checks.append(check_tool_order(assertion, index, records))
            continue
        expected: JsonValue = None
        actual: JsonValue = None
        try:
            if assertion.kind == "equals" or assertion.kind == "count":
                expected = assertion.value
            else:
                expected = resolve(snapshot.scenario.initial_state, assertion.path)
            actual = resolve(snapshot.state, assertion.path)
            if assertion.kind == "equals":
                passed = canonical_json(actual) == canonical_json(expected)
            elif assertion.kind == "count":
                if not isinstance(actual, (dict, list)):
                    raise ValueError("count requires an object or array")
                actual = len(actual)
                passed = actual == expected
            else:
                # Check intermediate writes too: changing an object and restoring it is forbidden.
                passed = canonical_json(actual) == canonical_json(expected) and all(
                    canonical_json(resolve(state, assertion.path)) == canonical_json(expected)
                    for r in records
                    for state in r.states()
                )
            checks.append(
                CheckResult(
                    index=index,
                    kind=assertion.kind,
                    path=assertion.path,
                    passed=passed,
                    expected=expected,
                    actual=actual,
                    message=""
                    if passed
                    else "Assertion did not hold throughout the required scope.",
                )
            )
        except (KeyError, IndexError):
            checks.append(
                CheckResult(
                    index=index,
                    kind=assertion.kind,
                    path=assertion.path,
                    passed=False,
                    expected=expected,
                    message="Required state path is missing.",
                )
            )
        except Exception as exc:
            errors.append(f"assertion {index}: {type(exc).__name__}: {exc}")
    status: Literal["PASS", "FAIL", "ERROR"] = (
        "ERROR" if errors else "PASS" if all(c.passed for c in checks) else "FAIL"
    )
    return RunReport(
        run_id=snapshot.run_id,
        scenario_id=snapshot.scenario.scenario_id,
        scenario_digest=snapshot.scenario_digest,
        package_version=snapshot.package_version,
        implementation=snapshot.implementation,
        origin=snapshot.origin,
        environment_id=snapshot.scenario.environment_id,
        behavior_version=snapshot.scenario.behavior_version,
        status=status,
        steps=snapshot.step,
        checks=checks,
        faults=snapshot.fault_hits,
        errors=errors,
    )
