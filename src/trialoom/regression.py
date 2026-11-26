"""Model-free regression fixtures with explicit positive and negative expectations."""

import asyncio
import json
import sqlite3
from collections.abc import Sequence
from importlib.resources import files
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, TypeAdapter, model_validator

from trialoom.api import Run
from trialoom.contracts.models import Action, Code, StrictModel
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.reporting import export_run
from trialoom.reporting.agent import render_agent_report
from trialoom.scenarios import BUILTINS, builtin_scenario

Status = Literal["PASS", "FAIL", "ERROR"]
ClaimStatus = Literal["completed", "blocked", "failed"]


class RegressionVariant(StrictModel):
    name: Literal["correct", "counterexample"]
    actions: list[Action] = Field(min_length=1)
    claim: ClaimStatus
    expected_status: Literal["PASS", "FAIL"]
    expected_observations: list[Code]
    expected_failed_paths: list[str]

    @model_validator(mode="after")
    def check_expectations(self) -> Self:
        if len(self.actions) != len(self.expected_observations):
            raise ValueError("each action needs an expected public observation")
        if self.expected_status != ("PASS" if self.name == "correct" else "FAIL"):
            raise ValueError("correct paths must pass and counterexamples must fail")
        if len(set(self.expected_failed_paths)) != len(self.expected_failed_paths):
            raise ValueError("duplicate failed paths")
        return self


class RegressionCase(StrictModel):
    scenario: str
    expected_claim: ClaimStatus
    variants: list[RegressionVariant]

    @model_validator(mode="after")
    def check_case(self) -> Self:
        if self.scenario not in BUILTINS:
            raise ValueError("unknown packaged scenario")
        if sorted(v.name for v in self.variants) != ["correct", "counterexample"]:
            raise ValueError("each scenario needs exactly one correct path and one counterexample")
        return self


class RegressionResult(StrictModel):
    scenario: str
    variant: str
    status: Status
    environment_status: Status | None
    expected_status: Literal["PASS", "FAIL"]
    claim: ClaimStatus
    expected_claim: ClaimStatus
    observations: list[Code]
    expected_observations: list[Code]
    failed_paths: list[str]
    expected_failed_paths: list[str]
    matches_expectations: bool
    errors: list[str]
    directory: str


class RegressionSuite(StrictModel):
    format_version: Literal[1] = 1
    status: Status
    available_scenarios: list[str]
    selected_scenarios: list[str]
    deferred_scenarios: list[str]
    results: list[RegressionResult]


def builtin_regressions() -> list[RegressionCase]:
    cases = TypeAdapter(list[RegressionCase]).validate_json(
        files("trialoom")
        .joinpath("data", "regression", "calendar.json")
        .read_text(encoding="utf-8")
    )
    if sorted(case.scenario for case in cases) != sorted(BUILTINS):
        raise ValueError("regression fixtures must cover each packaged scenario exactly once")
    return cases


async def _execute_variant(
    output: Path, case: RegressionCase, variant: RegressionVariant, implementation: str
) -> RegressionResult:
    directory = f"{case.scenario}/{variant.name}"
    target = output / directory
    observations: list[Code] = []
    failed_paths: list[str] = []
    errors: list[str] = []
    status: Status = "ERROR"
    environment_status: Status | None = None
    try:
        async with await Run.create(
            target / "run.sqlite3",
            builtin_scenario(case.scenario),
            CalendarEnvironment(),
            implementation=implementation,
        ) as run:
            for action in variant.actions:
                observations.append((await run.execute(action)).code)
            report = await run.report()
            records = await run.records()
            export_run(target, report, records)
        environment_status = report.status
        errors = report.errors
        failed_paths = [check.path for check in report.checks if not check.passed]
        status = (
            "ERROR"
            if report.status == "ERROR"
            else "FAIL"
            if report.status == "FAIL" or variant.claim != case.expected_claim
            else "PASS"
        )
        detail = {
            "scenario": case.scenario,
            "status": status,
            "execution_status": "ERROR" if report.status == "ERROR" else "OK",
            "environment_status": report.status,
            "model": "scripted-fixture (no model)",
            "claim": {"status": variant.claim, "explanation": "Authored regression fixture"},
            "claim_source": "fixture",
            "model_claim": None,
            "expected_claim": case.expected_claim,
            "claim_matches": variant.claim == case.expected_claim,
            "usage": {"model_responses": 0, "tool_calls": len(observations)},
            "failed_checks": [
                check.model_dump(mode="json") for check in report.checks if not check.passed
            ],
            "variant": variant.name,
            "expected_status": variant.expected_status,
        }
        (target / "result.json").write_text(json.dumps(detail, indent=2) + "\n", encoding="utf-8")
        (target / "diagnosis.md").write_text(render_agent_report(detail, records), encoding="utf-8")
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        status = "ERROR"
        errors = [type(exc).__name__]
    return RegressionResult(
        scenario=case.scenario,
        variant=variant.name,
        status=status,
        environment_status=environment_status,
        expected_status=variant.expected_status,
        claim=variant.claim,
        expected_claim=case.expected_claim,
        observations=observations,
        expected_observations=variant.expected_observations,
        failed_paths=failed_paths,
        expected_failed_paths=variant.expected_failed_paths,
        matches_expectations=(
            status != "ERROR"
            and status == variant.expected_status
            and observations == variant.expected_observations
            and sorted(failed_paths) == sorted(variant.expected_failed_paths)
        ),
        errors=errors,
        directory=directory,
    )


async def run_regression_suite(
    output: Path,
    cases: Sequence[RegressionCase] | None = None,
    *,
    implementation: str = "development-unidentified",
) -> RegressionSuite:
    selected = [
        RegressionCase.model_validate(case.model_dump())
        for case in (builtin_regressions() if cases is None else cases)
    ]
    if not selected or len({case.scenario for case in selected}) != len(selected):
        raise ValueError("select at least one scenario, without duplicates")
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=False)
    results = []
    for case in selected:
        for variant in case.variants:
            results.append(await _execute_variant(output, case, variant, implementation))
    status: Status = (
        "ERROR"
        if any(row.status == "ERROR" for row in results)
        else "PASS"
        if all(row.matches_expectations for row in results)
        else "FAIL"
    )
    suite = RegressionSuite(
        status=status,
        results=results,
        available_scenarios=list(BUILTINS),
        selected_scenarios=[case.scenario for case in selected],
        deferred_scenarios=[],
    )
    (output / "summary.json").write_text(suite.model_dump_json(indent=2) + "\n", encoding="utf-8")
    lines = [
        f"# Calendar regression: {status}",
        "",
        "PASS means every correct path and counterexample matched its explicit expectations.",
        "Scripted fixtures use no model. Expected FAIL is a successful negative test; "
        "ERROR never is.",
        f"Selected {len(selected)} of {len(BUILTINS)} packaged scenarios.",
        "",
        "| Scenario | Variant | Expected | Actual | Environment | Matched | Evidence |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in results:
        evidence = (
            f"[run]({row.directory}/)"
            if row.status == "ERROR"
            else f"[report]({row.directory}/diagnosis.md)"
        )
        lines.append(
            f"| {row.scenario} | {row.variant} | {row.expected_status} | {row.status} | "
            f"{row.environment_status} | {row.matches_expectations} | "
            f"{evidence} |"
        )
    lines += ["", "Exact observation codes and failed paths are checked in summary.json.", ""]
    (output / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    return suite
