import asyncio
import json
import runpy
from pathlib import Path

import pytest

from trialoom.integrations.calendar import CalendarTools
from trialoom.integrations.runner import AgentBudget, CompletionClaim, evaluate_calendar_agent
from trialoom.scenarios import builtin_scenario
from trialoom.snapshots import load_checkpoint

consumer = runpy.run_path(str(Path(__file__).parents[1] / "examples/consumer_calendar.py"))


@pytest.mark.parametrize("faulty", [False, True])
async def test_standalone_consumer_claims_evidence_and_baseline(tmp_path, faulty):
    output = tmp_path / "consumer"
    assert await consumer["main"](output, faulty) == (1 if faulty else 0)
    gate = json.loads((output / "replay/summary.json").read_text())
    assert gate["status"] == "MATCH" and gate["complete"]
    for name in ("response-lost", "version-conflict", "no-permission"):
        result = json.loads((output / name / "result.json").read_text())
        assert result["status"] == ("FAIL" if faulty else "PASS")
        assert (output / name / "diagnosis.md").is_file()
    denied = json.loads((output / "no-permission/result.json").read_text())
    assert denied["environment_status"] == "PASS"
    assert denied["claim_matches"] is not faulty


async def test_public_tool_contract_uses_copies_and_keeps_hidden_state_private(run):
    tools = CalendarTools(run.call)
    schema = tools.schemas()
    assert "request_key" in schema["create_event"]["properties"]
    schema.clear()
    assert len(tools.schemas()) == 7
    result = await tools.invoke("get_event", {"calendar_id": "team", "event_id": "review"})
    assert set(result) == {"code", "data", "message"}
    for name in ("snapshot", "report", "records", "reset"):
        assert not hasattr(tools, name)
    assert (await tools.invoke("missing", {}))["code"] == "UNSUPPORTED_TOOL"
    assert len(await run.records()) == 1


@pytest.mark.parametrize("key", [12, True, ""])
async def test_bad_request_keys_return_public_validation_error(run, create_args, key):
    arguments = {**create_args, "request_key": key}
    assert (await CalendarTools(run.call).invoke("create_event", arguments))[
        "code"
    ] == "INVALID_INPUT"
    assert arguments["request_key"] == key
    assert not await run.records()


@pytest.mark.parametrize("tool", ["list_calendars", "missing", "create_event"])
async def test_budget_counts_invalid_calls_and_cannot_be_swallowed(tmp_path, tool):
    async def agent(task, tools):
        for _ in range(3):
            try:
                await tools.invoke(tool, {"request_key": 5} if tool == "create_event" else {})
            except RuntimeError:
                pass
        return CompletionClaim(status="blocked", explanation="ignored budget")

    result = await evaluate_calendar_agent(
        agent,
        builtin_scenario("no-permission"),
        tmp_path / "run",
        task="Move meeting",
        expected_claim="blocked",
        budget=AgentBudget(max_calls=1),
    )
    assert result.execution_status == "BUDGET_EXHAUSTED" and result.status == "ERROR"
    assert result.attempted_calls == 3 and result.environment_steps <= 1


@pytest.mark.parametrize("swallow", [False, True])
async def test_timeout_retains_evidence_and_revokes_capability(tmp_path, swallow):
    captured = []

    async def agent(task, tools):
        captured.append(tools)
        await tools.invoke("list_calendars", {})
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if not swallow:
                raise
        return CompletionClaim(status="blocked", explanation="timeout ignored")

    result = await evaluate_calendar_agent(
        agent,
        builtin_scenario("no-permission"),
        tmp_path / "run",
        task="Move",
        expected_claim="blocked",
        budget=AgentBudget(timeout_seconds=0.15),
    )
    assert result.status == "ERROR" and result.execution_status == "TIMEOUT"
    assert load_checkpoint(tmp_path / "run/checkpoint.json").snapshot.step == 1
    with pytest.raises(RuntimeError, match="finished"):
        await captured[0].invoke("list_calendars", {})


@pytest.mark.parametrize("kind", ["exception", "invalid", "mutated"])
async def test_callback_errors_export_without_exception_secret(tmp_path, kind):
    async def agent(task, tools):
        if kind == "exception":
            raise RuntimeError("DO_NOT_PERSIST_SECRET")
        if kind == "invalid":
            return {"status": "invented", "explanation": "DO_NOT_PERSIST_SECRET"}
        claim = CompletionClaim(status="blocked", explanation="test")
        claim.status = "invented"
        return claim

    output = tmp_path / "run"
    result = await evaluate_calendar_agent(
        agent, builtin_scenario("no-permission"), output, task="Move", expected_claim="blocked"
    )
    assert result.execution_status == ("ERROR" if kind == "exception" else "INVALID_OUTPUT")
    assert result.status == "ERROR"
    assert "DO_NOT_PERSIST_SECRET" not in (output / "result.json").read_text()
    assert (output / "checkpoint.json").is_file()


async def test_runner_never_overwrites_output(tmp_path):
    output = tmp_path / "run"
    output.mkdir()

    async def agent(task, tools):
        raise AssertionError("must not execute")

    with pytest.raises(FileExistsError):
        await evaluate_calendar_agent(
            agent, builtin_scenario("no-permission"), output, task="Move", expected_claim="blocked"
        )
    assert not list(output.iterdir())


def test_sdk_loaded_only_when_factory_requested(monkeypatch):
    from trialoom.integrations import pydantic_ai

    def missing(name):
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(pydantic_ai, "import_module", missing)
    with pytest.raises(RuntimeError, match=r"trialoom\[agent\]"):
        pydantic_ai.make_calendar_tools(None)


async def test_timed_out_accepted_write_drains_before_checkpoint(tmp_path, monkeypatch):
    import threading

    from trialoom.integrations import runner

    release = threading.Event()

    class Slow(runner.CalendarEnvironment):
        def transition(self, state, action, context):
            if not release.wait(5):
                raise RuntimeError("test timed out")
            return super().transition(state, action, context)

    monkeypatch.setattr(runner, "CalendarEnvironment", Slow)

    async def agent(task, tools):
        await tools.invoke(
            "create_event",
            {
                "calendar_id": "team",
                "title": "Planning",
                "start": "2026-10-23T09:00:00Z",
                "end": "2026-10-23T10:00:00Z",
                "request_key": "one",
            },
        )
        return CompletionClaim(status="completed", explanation="unreachable")

    timer = asyncio.get_running_loop().call_later(0.25, release.set)
    try:
        result = await evaluate_calendar_agent(
            agent,
            builtin_scenario("response-lost"),
            tmp_path / "run",
            task="Create",
            expected_claim="completed",
            budget=AgentBudget(timeout_seconds=0.1),
        )
    finally:
        release.set()
        timer.cancel()
    assert result.execution_status == "TIMEOUT" and result.environment_status == "PASS"
    saved = load_checkpoint(tmp_path / "run/checkpoint.json")
    assert saved.snapshot.step == 1 and len(saved.snapshot.state["events"]) == 1
    assert saved.records[0].observation.code == "UNKNOWN"
