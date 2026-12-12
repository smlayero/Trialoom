"""Agent callback evaluation with explicit host policy and portable evidence."""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from trialoom.api import Run
from trialoom.contracts import Scenario
from trialoom.contracts.models import StrictModel
from trialoom.environments.builtin import builtin_environment
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.environments.records import RecordEnvironment
from trialoom.integrations.calendar import CalendarTools
from trialoom.reporting import export_run
from trialoom.reporting.agent import render_agent_report
from trialoom.scoring import Rubric, assess_run, render_assessment

ClaimStatus = Literal["completed", "blocked", "failed"]
ExecutionStatus = Literal[
    "OK", "BUDGET_EXHAUSTED", "TIMEOUT", "INVALID_OUTPUT", "CANCELLED", "ERROR"
]


class CompletionClaim(StrictModel):
    status: ClaimStatus
    explanation: str


class AgentBudget(StrictModel):
    max_calls: int = Field(default=12, ge=1)
    timeout_seconds: float = Field(default=180.0, gt=0)


class AgentResult(StrictModel):
    format_version: Literal[1] = 1
    run_id: str
    scenario: str
    agent_name: str
    status: Literal["PASS", "FAIL", "ERROR"]
    execution_status: ExecutionStatus
    environment_status: Literal["PASS", "FAIL", "ERROR"]
    claim: CompletionClaim | None
    expected_claim: ClaimStatus
    claim_matches: bool
    attempted_calls: int
    environment_steps: int
    error_type: str | None
    budget: AgentBudget


class ToolBudgetExceeded(RuntimeError):
    pass


class EvaluationCancelled(RuntimeError):
    """The host explicitly ended this evaluation and requested final evidence."""


AgentCallback = Callable[[str, CalendarTools], Awaitable[CompletionClaim]]


async def evaluate_calendar_agent(
    agent: AgentCallback,
    scenario: Scenario,
    output: Path,
    *,
    task: str,
    expected_claim: ClaimStatus,
    agent_name: str = "external-callback",
    budget: AgentBudget | None = None,
    implementation: str = "development-unidentified",
    scoring: Rubric | None = None,
) -> AgentResult:
    """Pass an explicit public task and tool capability to a caller-owned agent.

    Model-request budgets, prompts, controllers and credentials remain caller-owned.
    Accepted environment calls drain before evidence is captured, even on timeout.
    """
    budget = AgentBudget.model_validate((budget or AgentBudget()).model_dump())
    scenario = Scenario.model_validate(scenario.model_dump(mode="json"))
    rubric = Rubric.model_validate((scoring or Rubric.default(scenario)).model_dump(mode="json"))
    rubric.check(scenario)
    if not task.strip() or expected_claim not in {"completed", "blocked", "failed"}:
        raise ValueError("explicit public task and valid expected claim are required")
    engine = builtin_environment(scenario, calendar=CalendarEnvironment)
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=False)
    claim = None
    execution: ExecutionStatus = "OK"
    error_type = None
    attempted = 0
    active = True
    exhausted = False
    async with await Run.create(
        output / "run.sqlite3",
        scenario,
        engine,
        implementation=implementation,
    ) as run:

        def before_invoke() -> None:
            nonlocal attempted, exhausted
            if not active:
                raise RuntimeError("agent evaluation has finished")
            attempted += 1
            if attempted > budget.max_calls:
                exhausted = True
                raise ToolBudgetExceeded("tool budget exhausted")

        catalog = (
            {
                name: (engine.tools[name].description, schema)
                for name, schema in engine.schemas().items()
            }
            if isinstance(engine, RecordEnvironment)
            else None
        )
        public = CalendarTools(run.call, before_invoke=before_invoke, catalog=catalog)
        timeout = asyncio.timeout(budget.timeout_seconds)
        try:
            async with timeout:
                returned = await agent(task, public)
                claim = CompletionClaim.model_validate(
                    returned.model_dump() if isinstance(returned, CompletionClaim) else returned
                )
            if timeout.expired():
                execution = "TIMEOUT"
        except ToolBudgetExceeded:
            execution = "BUDGET_EXHAUSTED"
        except EvaluationCancelled:
            execution = "CANCELLED"
        except TimeoutError:
            execution = "TIMEOUT"
        except ValidationError:
            execution = "INVALID_OUTPUT"
        except Exception as exc:
            execution = "ERROR"
            error_type = type(exc).__name__
        finally:
            active = False
        if exhausted:
            execution = "BUDGET_EXHAUSTED"
        # Capture is queued after accepted calls on the run's serialized worker.
        checkpoint = await run.save_checkpoint(output / "checkpoint.json")
        report = await run.report()
        export_run(output, report, checkpoint.records)
        matches = claim is not None and claim.status == expected_claim
        result = AgentResult(
            run_id=report.run_id,
            scenario=scenario.scenario_id,
            agent_name=agent_name,
            status="ERROR"
            if execution != "OK" or report.status == "ERROR"
            else "PASS"
            if report.status == "PASS" and matches
            else "FAIL",
            execution_status=execution,
            environment_status=report.status,
            claim=claim,
            expected_claim=expected_claim,
            claim_matches=matches,
            attempted_calls=attempted,
            environment_steps=report.steps,
            error_type=error_type,
            budget=budget,
        )
    (output / "result.json").write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
    assessment = assess_run(
        report,
        checkpoint.records,
        rubric,
        execution_status=execution,
        claim_matches=matches,
        expected_claim=expected_claim,
        agent_name=agent_name,
    )
    (output / "assessment.json").write_text(
        assessment.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    (output / "assessment.md").write_text(render_assessment(assessment), encoding="utf-8")
    summary = {
        **result.model_dump(mode="json"),
        "model": agent_name,
        "claim_source": "agent-callback",
        "usage": {"tool_calls": attempted},
        "failed_checks": [
            check.model_dump(mode="json") for check in report.checks if not check.passed
        ],
    }
    (output / "diagnosis.md").write_text(
        render_agent_report(summary, checkpoint.records), encoding="utf-8"
    )
    return result
