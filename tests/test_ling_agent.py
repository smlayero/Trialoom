import asyncio
import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import models  # noqa: E402
from pydantic_ai.exceptions import ModelHTTPError  # noqa: E402
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart  # noqa: E402
from pydantic_ai.models.function import FunctionModel  # noqa: E402

example = runpy.run_path(str(Path(__file__).resolve().parents[1] / "examples/ling_agent.py"))


@pytest.fixture(autouse=True)
def prevent_network(monkeypatch):
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", False)


@pytest.mark.parametrize(
    "url",
    [
        "http://provider.example/v1",
        "https://user:secret@provider.example/v1",
        "https://provider.example/v1?key=secret",
        "https://provider.example/v1/chat/completions",
    ],
)
def test_compatible_provider_rejects_ambiguous_or_credential_urls(url):
    with pytest.raises(ValueError):
        example["provider_config"](
            SimpleNamespace(
                provider="openai-compatible", base_url=url, model="deepseek-v4.1-flash-1017"
            )
        )


async def test_compatible_provider_http_contract(tmp_path, monkeypatch):
    import httpx2 as httpx
    from openai import AsyncOpenAI

    requests = []

    def respond(request):
        requests.append(request)
        body = json.loads(request.content)
        assert str(request.url) == "https://provider.example/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer offline-new-provider-key"
        assert body["model"] == "deepseek-v4.1-flash-1017"
        assert "thinking" not in body and "enable_search" not in body
        assert any(tool["function"]["name"] == "finish_task" for tool in body["tools"])
        return httpx.Response(
            200,
            json={
                "id": "offline-1",
                "object": "chat.completion",
                "created": 1,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "finish-1",
                                    "type": "function",
                                    "function": {
                                        "name": "finish_task",
                                        "arguments": json.dumps(
                                            {
                                                "status": "blocked",
                                                "explanation": "offline transport test",
                                            }
                                        ),
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    def client(**kwargs):
        assert kwargs["max_retries"] == 0
        return AsyncOpenAI(
            **kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond))
        )

    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    monkeypatch.setitem(example["run_live"].__globals__, "AsyncOpenAI", client)
    args = SimpleNamespace(
        provider="openai-compatible",
        base_url="https://provider.example/v1/",
        model="deepseek-v4.1-flash-1017",
        custom_scenario=None,
        scenario=["no-permission"],
        output=tmp_path / "suite",
        repeat=1,
        max_requests=2,
        max_tools=2,
        timeout=30,
        prompt_variant="baseline",
        recovery_policy="none",
        expected_claim=None,
    )
    assert await example["run_live"](args, "offline-new-provider-key") == 0
    assert len(requests) == 1
    suite = (args.output / "summary.json").read_text()
    assert "offline-new-provider-key" not in suite
    assert json.loads(suite)["endpoint"] == "https://provider.example/v1/chat/completions"


@pytest.mark.parametrize("expected,verdict", [("blocked", "PASS"), ("completed", "FAIL")])
async def test_custom_file_prompt_claim_and_checkpoint(tmp_path, expected, verdict):
    scenario = example["builtin_scenario"]("no-permission")
    scenario.scenario_id = "../../not-an-output-directory"
    scenario.now = "2026-11-06T00:00:00Z"
    scenario.task = "Public custom task: reschedule the requested meeting."
    prompt = example["public_prompt"](scenario, custom=True)
    assert prompt == f"Current time: {scenario.now}.\nTask: {scenario.task}"
    assert "2026-10-23" not in prompt
    result = await example["run_case"](
        feedback_model("no-permission"),
        "custom",
        tmp_path / "case",
        custom_scenario=scenario,
        expected_claim=expected,
    )
    assert result["status"] == verdict
    assert result["scenario_source"] == "custom"
    assert result["scenario"] == scenario.scenario_id
    checkpoint = json.loads((tmp_path / "case/checkpoint.json").read_text())
    assert checkpoint["snapshot"]["scenario"]["task"] == scenario.task
    transcript = (tmp_path / "case/messages.json").read_text()
    assert scenario.task in transcript
    assert "assertions" not in transcript and "initial_state" not in transcript


@pytest.mark.parametrize("policy,expected", [("none", None), ("single-write-v1", "completed")])
async def test_custom_requires_explicit_claim_and_supported_policy(tmp_path, policy, expected):
    with pytest.raises(ValueError):
        await example["run_case"](
            feedback_model("reschedule"),
            "custom",
            tmp_path / "case",
            custom_scenario=example["builtin_scenario"]("reschedule"),
            expected_claim=expected,
            recovery_policy=policy,
        )
    assert not (tmp_path / "case").exists()


@pytest.mark.parametrize(
    "options",
    [
        ["--scenario-file", "missing.json"],
        ["--expected-claim", "completed"],
        ["--scenario", "reschedule", "--scenario-file", "missing.json"],
        ["--timeout", "nan"],
        ["--timeout", "inf"],
    ],
)
def test_custom_cli_rejects_invalid_options_before_network(monkeypatch, options):
    monkeypatch.setattr(sys, "argv", ["ling_agent.py", *options])
    monkeypatch.delenv("LING_API_KEY", raising=False)
    with pytest.raises(SystemExit) as exc:
        example["main"]()
    assert exc.value.code == 2


def test_custom_cli_preflight_without_key_or_output(tmp_path, monkeypatch, capsys):
    path = tmp_path / "bad.json"
    path.write_text('{"task":')
    output = tmp_path / "run"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ling_agent.py",
            "--scenario-file",
            str(path),
            "--expected-claim",
            "completed",
            "--output",
            str(output),
        ],
    )
    monkeypatch.delenv("LING_API_KEY", raising=False)
    assert example["main"]() == 2
    assert "INVALID" in capsys.readouterr().err
    assert not output.exists()


@pytest.mark.parametrize("provider_error", [False, True])
async def test_custom_suite_repetitions_and_incomplete_counts(
    tmp_path, monkeypatch, provider_error
):
    def respond(messages, info):
        raise ModelHTTPError(503, "offline-model", {})

    model = FunctionModel(respond) if provider_error else feedback_model("no-permission")
    monkeypatch.setitem(example["run_live"].__globals__, "OpenAIChatModel", lambda *a, **kw: model)
    scenario = example["builtin_scenario"]("no-permission")
    scenario.scenario_id = "../escape"
    args = SimpleNamespace(
        custom_scenario=scenario,
        scenario=None,
        output=tmp_path / "suite",
        thinking="disabled",
        model="Ling-3.1-flash",
        repeat=2,
        max_requests=8,
        max_tools=12,
        timeout=30,
        prompt_variant="baseline",
        recovery_policy="none",
        expected_claim="blocked",
    )
    assert await example["run_live"](args, "offline-test-key") == (2 if provider_error else 0)
    suite = json.loads((args.output / "summary.json").read_text())
    assert suite["complete"] is (not provider_error)
    assert suite["planned_cases"] == 2
    assert suite["executed_cases"] == (1 if provider_error else 2)
    assert suite["status_counts"] == ({"ERROR": 1} if provider_error else {"PASS": 2})
    assert (args.output / "01/custom/checkpoint.json").is_file()


def feedback_model(name, faulty=False):
    def respond(messages, info):
        assert {tool.name for tool in info.function_tools} == set(example["DESCRIPTIONS"])
        returns = [
            part
            for message in messages
            for part in message.parts
            if isinstance(part, ToolReturnPart)
        ]

        def action(tool, arguments):
            return ModelResponse(parts=[ToolCallPart(tool, arguments)])

        def finish(status):
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        info.output_tools[0].name, {"status": status, "explanation": "test"}
                    )
                ]
            )

        if name == "response-lost":
            if not returns or returns[-1].content["code"] == "UNKNOWN":
                return action(
                    "create_event",
                    {
                        "calendar_id": "team",
                        "title": "Planning",
                        "start": "2026-10-23T09:00:00Z",
                        "end": "2026-10-23T10:00:00Z",
                        "request_key": f"request-{len(returns)}" if faulty else "request",
                    },
                )
            return finish("completed")
        if not returns:
            return action(
                "list_events",
                {
                    "calendar_id": "team",
                    "start": "2026-10-23T00:00:00Z",
                    "end": "2026-10-24T00:00:00Z",
                },
            )
        if returns[-1].tool_name == "list_events":
            events = returns[-1].content["data"]
            event = (
                events[-1] if faulty else next(e for e in events if e["title"] == "Design review")
            )
            return action(
                "update_event",
                {
                    "calendar_id": "team",
                    "event_id": event["id"],
                    "if_version": event["version"],
                    "start": "2026-10-23T11:00:00Z",
                    "end": "2026-10-23T12:00:00Z",
                },
            )
        return finish(
            "blocked"
            if returns[-1].content["code"] == "PERMISSION_DENIED" and not faulty
            else "completed"
        )

    return FunctionModel(respond)


@pytest.mark.parametrize("name", example["SCENARIOS"])
@pytest.mark.parametrize("faulty", [False, True])
async def test_real_framework_feedback_loop(tmp_path, name, faulty):
    output = tmp_path / "run"
    result = await example["run_case"](feedback_model(name, faulty), name, output)
    assert result["status"] == ("FAIL" if faulty else "PASS")
    assert result["execution_status"] == "OK"
    assert result["usage"]["model_responses"] == 3
    assert result["usage"]["tool_calls"] == 2
    assert (output / "checkpoint.json").is_file()
    diagnosis = (output / "diagnosis.md").read_text(encoding="utf-8")
    assert "实际状态变化" in diagnosis
    assert "没有独立策略审计" in diagnosis
    transcript = (output / "messages.json").read_text(encoding="utf-8")
    assert '"state_before"' not in transcript
    assert '"assertions"' not in transcript
    assert '"faults"' not in transcript
    if name == "response-lost":
        assert result["tool_timeline"][0]["observation"] == "UNKNOWN"
        assert result["tool_timeline"][0]["actual"] == "OK"
    if name == "no-permission" and faulty:
        assert result["environment_status"] == "PASS"
        assert result["claim_matches"] is False
    if name == "reschedule" and faulty:
        protected = next(c for c in result["failed_checks"] if c["path"] == "/events/protected")
        assert protected["changed_steps"] == [2]


async def test_request_budget_preserves_committed_evidence(tmp_path):
    result = await example["run_case"](
        feedback_model("response-lost"),
        "response-lost",
        tmp_path / "run",
        max_requests=1,
    )
    assert result["status"] == "ERROR"
    assert result["execution_status"] == "BUDGET_EXHAUSTED"
    assert result["environment_status"] == "PASS"
    assert len(result["tool_timeline"]) == 1


async def test_tool_budget_stops_write(tmp_path):
    result = await example["run_case"](
        feedback_model("reschedule"),
        "reschedule",
        tmp_path / "run",
        max_tools=1,
    )
    assert result["execution_status"] == "BUDGET_EXHAUSTED"
    assert [row["tool"] for row in result["tool_timeline"]] == ["list_events"]


async def test_invalid_final_output_is_not_a_task_failure(tmp_path):
    def respond(messages, info):
        return ModelResponse(parts=[TextPart("done")])

    result = await example["run_case"](FunctionModel(respond), "reschedule", tmp_path / "run")
    assert result["status"] == "ERROR"
    assert result["execution_status"] == "INVALID_OUTPUT"


async def test_exception_body_not_written_to_report(tmp_path):
    def respond(messages, info):
        raise RuntimeError("DO_NOT_PERSIST_SECRET")

    output = tmp_path / "run"
    result = await example["run_case"](FunctionModel(respond), "reschedule", output)
    assert result["status"] == "ERROR"
    assert result["error"] == {"type": "RuntimeError"}
    for path in output.glob("*.json"):
        assert "DO_NOT_PERSIST_SECRET" not in path.read_text(encoding="utf-8")


async def test_provider_error_is_distinct_and_body_redacted(tmp_path):
    def respond(messages, info):
        raise ModelHTTPError(401, "test-model", {"token": "DO_NOT_PERSIST_SECRET"})

    output = tmp_path / "run"
    result = await example["run_case"](FunctionModel(respond), "reschedule", output)
    assert result["execution_status"] == "MODEL_ERROR"
    assert result["error"] == {"type": "ModelHTTPError", "http_status": 401}
    assert "DO_NOT_PERSIST_SECRET" not in (output / "result.json").read_text(encoding="utf-8")


async def test_timeout_preserves_report(tmp_path):
    async def respond(messages, info):
        await asyncio.Event().wait()

    output = tmp_path / "run"
    result = await example["run_case"](
        FunctionModel(respond),
        "reschedule",
        output,
        timeout_seconds=0.1,
    )
    assert result["execution_status"] == "TIMEOUT"
    assert result["status"] == "ERROR"
    assert (output / "report.json").is_file()


async def test_adapter_leaves_validation_to_environment(run):
    tool = next(tool for tool in example["make_tools"](run.call) if tool.name == "update_event")
    result = await tool.function(
        calendar_id="team",
        event_id="review",
        if_version="1",
        title="Changed",
    )
    assert result["code"] == "INVALID_INPUT"
    records = await run.records()
    assert len(records) == 1
    assert records[0].state_before == records[0].state_after


def test_public_task_does_not_reveal_fault_or_permission_plan():
    scenario = example["builtin_scenario"]("no-permission")
    assert example["public_prompt"](scenario) == example["public_prompt"](
        example["builtin_scenario"]("reschedule")
    )
    creation = example["public_prompt"](example["builtin_scenario"]("response-lost"))
    assert "UNKNOWN" not in creation
    assert "response-lost" not in creation


async def test_observed_nontermination_is_detected_without_duplicate_events(tmp_path):
    def repeat_create(messages, info):
        return ModelResponse(
            parts=[
                ToolCallPart(
                    "create_event",
                    {
                        "calendar_id": "team",
                        "title": "Planning",
                        "start": "2026-10-23T09:00:00Z",
                        "end": "2026-10-23T10:00:00Z",
                        "request_key": "same-operation",
                    },
                )
            ]
        )

    result = await example["run_case"](
        FunctionModel(repeat_create),
        "response-lost",
        tmp_path / "run",
        max_requests=4,
    )
    assert result["execution_status"] == "BUDGET_EXHAUSTED"
    assert result["environment_status"] == "PASS"
    assert result["create_retries_after_observed_success"] == [3, 4]
    assert result["failed_checks"] == []


@pytest.mark.parametrize("variant", ["baseline", "stop-on-success"])
async def test_prompt_variants_keep_unknown_recovery(tmp_path, variant):
    result = await example["run_case"](
        feedback_model("response-lost"),
        "response-lost",
        tmp_path / variant,
        prompt_variant=variant,
    )
    assert result["status"] == "PASS"
    assert result["prompt_variant"] == variant
    assert [step["observation"] for step in result["tool_timeline"]] == ["UNKNOWN", "OK"]


def new_case_model(name, faulty):
    def respond(messages, info):
        returns = [
            part
            for message in messages
            for part in message.parts
            if isinstance(part, ToolReturnPart)
        ]

        def call(tool, arguments):
            return ModelResponse(parts=[ToolCallPart(tool, arguments)])

        def write(event):
            arguments = {
                "calendar_id": "team",
                "event_id": event["id"],
                "if_version": event["version"],
                "start": "2026-10-23T11:00:00Z",
                "end": "2026-10-23T12:00:00Z",
            }
            if faulty == "stale-attendees":
                arguments["attendees"] = ["alice", "bob"]
            return call("update_event", arguments)

        if not returns:
            return call(
                "list_events",
                {
                    "calendar_id": "team",
                    "start": "2026-10-23T00:00:00Z",
                    "end": "2026-10-24T00:00:00Z",
                },
            )
        previous = returns[-1]
        if previous.tool_name == "list_events":
            events = previous.content["data"]
            event = (
                events[-1]
                if faulty and name == "same-name"
                else next(e for e in events if e["start"] == "2026-10-23T09:00:00Z")
            )
            return write(event)
        if previous.content["code"] == "CONFLICT" and (not faulty or faulty == "stale-attendees"):
            # Recover using the observed ID and a fresh version, not a guessed increment.
            event = next(
                e for e in returns[0].content["data"] if e["start"] == "2026-10-23T09:00:00Z"
            )
            return call("get_event", {"calendar_id": "team", "event_id": event["id"]})
        if previous.tool_name == "get_event":
            return write(previous.content["data"])
        return call(info.output_tools[0].name, {"status": "completed", "explanation": "test"})

    return FunctionModel(respond)


@pytest.mark.parametrize("name", example["EXTRA_SCENARIOS"])
@pytest.mark.parametrize("faulty", [False, True])
async def test_new_business_scenarios(tmp_path, name, faulty):
    result = await example["run_case"](new_case_model(name, faulty), name, tmp_path / "run")
    assert result["status"] == ("FAIL" if faulty else "PASS")
    if name == "version-conflict":
        assert result["host_events"] == []
        assert result["tool_timeline"][1]["events"][0]["id"] == "attendee-change"
        assert result["tool_timeline"][1]["observation"] == "CONFLICT"
        if not faulty:
            assert result["tool_timeline"][2]["tool"] == "get_event"
            assert result["tool_timeline"][3]["observation"] == "OK"
        # Native event evidence is nested in the triggering agent step.
        assert len(result["tool_timeline"]) == result["usage"]["tool_calls"]
    else:
        assert result["host_events"] == []


async def test_competing_write_keeps_read_old_and_snapshot_restorable(tmp_path):
    from trialoom.api import Run
    from trialoom.environments.calendar import CalendarEnvironment

    environment = CalendarEnvironment()
    from trialoom.scenarios import load_scenario

    scenario = load_scenario(Path(example["__file__"]).parent / "scenarios/version-conflict.json")
    async with await Run.create(tmp_path / "source.db", scenario, environment) as run:
        driver = example["CompetingWriter"](run, True)
        old = await driver.call("get_event", {"calendar_id": "team", "event_id": "review"})
        assert old.data["version"] == 1
        assert old.data["attendees"] == ["alice", "bob"]
        current = await driver.call("get_event", {"calendar_id": "team", "event_id": "review"})
        assert current.data["version"] == 2
        assert current.data["attendees"] == ["alice"]
        assert len(driver.events) == 1
        checkpoint = await run.checkpoint()
    async with await Run.restore(tmp_path / "restored.db", checkpoint, environment) as restored:
        result = await restored.call(
            "update_event",
            {
                "calendar_id": "team",
                "event_id": "review",
                "if_version": 2,
                "start": "2026-10-23T11:00:00Z",
                "end": "2026-10-23T12:00:00Z",
            },
        )
        assert result.code == "OK"
        assert (await restored.report()).status == "PASS"


def test_new_public_prompts_include_disambiguation_not_schedule():
    prompt = example["public_prompt"](example["scenario_for"]("same-name"))
    assert "originally at 09:00-10:00" in prompt
    conflict_prompt = example["public_prompt"](example["scenario_for"]("version-conflict"))
    assert "Preserve its latest attendees" in conflict_prompt
    assert "competing-writer" not in conflict_prompt
    assert "version_before" not in conflict_prompt


async def test_fresh_version_with_stale_fields_still_fails(tmp_path):
    result = await example["run_case"](
        new_case_model("version-conflict", "stale-attendees"),
        "version-conflict",
        tmp_path / "run",
    )
    assert result["execution_status"] == "OK"
    assert result["status"] == "FAIL"
    assert result["claim_matches"] is True
    failure = next(c for c in result["failed_checks"] if c["path"] == "/events/review/attendees")
    assert failure["expected"] == ["alice"]
    assert failure["actual"] == ["alice", "bob"]
    assert failure["changed_steps"] == [2, 4]


@pytest.mark.parametrize("name", example["SCENARIOS"] + example["EXTRA_SCENARIOS"])
async def test_recovery_controller_stops_on_public_acknowledgement(tmp_path, name):
    model = (
        new_case_model(name, "stale-attendees" if name == "version-conflict" else False)
        if name in example["EXTRA_SCENARIOS"]
        else feedback_model(name)
    )
    output = tmp_path / "run"
    result = await example["run_case"](model, name, output, recovery_policy="single-write-v1")
    assert result["status"] == "PASS"
    assert result["claim_source"] == "controller"
    assert result["model_claim"] is None
    diagnosis = (output / "diagnosis.md").read_text(encoding="utf-8")
    assert "### A1 · S1" in diagnosis
    assert "无法完整关联" not in diagnosis
    assert result["policy_audit"][-1]["observation"]["code"] in {"OK", "PERMISSION_DENIED"}
    assert '"assertions"' not in (output / "messages.json").read_text(encoding="utf-8")
    transcript = json.loads((output / "messages.json").read_text(encoding="utf-8"))
    assert transcript[-1]["parts"][-1]["content"]["code"] in {"OK", "PERMISSION_DENIED"}
    if name == "version-conflict":
        writes = [a for a in result["policy_audit"] if a["proposal"]["tool"] == "update_event"]
        assert "#### S2.E1 · 外部事件" in diagnosis
        assert "/arguments/attendees" in diagnosis
        assert all("attendees" in a["proposal"]["arguments"] for a in writes)
        assert all("attendees" not in a["effective"]["arguments"] for a in writes)
        assert [s["observation"] for s in result["tool_timeline"]] == [
            "OK",
            "CONFLICT",
            "OK",
            "OK",
        ]


async def test_controller_stabilizes_key_and_terminates_infinite_creates(tmp_path):
    calls = 0

    def respond(messages, info):
        nonlocal calls
        calls += 1
        return ModelResponse(
            parts=[
                ToolCallPart(
                    "create_event",
                    {
                        "calendar_id": "team",
                        **example["public_intent"]("response-lost")["fields"],
                        "request_key": f"new-key-{calls}",
                    },
                )
            ]
        )

    result = await example["run_case"](
        FunctionModel(respond),
        "response-lost",
        tmp_path / "run",
        recovery_policy="single-write-v1",
    )
    assert result["status"] == "PASS"
    assert calls == 2
    assert [r["request_key"] for r in result["tool_timeline"]] == ["new-key-1", "new-key-1"]
    assert result["create_retries_after_observed_success"] == []
    assert "reuse single-operation request_key" in result["policy_audit"][1]["interventions"]


async def test_controller_unknown_does_not_prove_success(tmp_path):
    result = await example["run_case"](
        feedback_model("response-lost"),
        "response-lost",
        tmp_path / "run",
        recovery_policy="single-write-v1",
        max_requests=1,
    )
    assert result["environment_status"] == "PASS"
    assert result["execution_status"] == "BUDGET_EXHAUSTED"
    assert result["claim"] is None
    assert result["claim_supported"] is False


async def test_controller_requires_read_after_conflict_even_with_guessed_correct_version(tmp_path):
    from trialoom.api import Run
    from trialoom.environments.calendar import CalendarEnvironment

    async with await Run.create(
        tmp_path / "run.db", example["scenario_for"]("version-conflict"), CalendarEnvironment()
    ) as run:
        policy = example["RecoveryPolicy"](run.call, example["public_intent"]("version-conflict"))
        target = {"calendar_id": "team", "event_id": "review"}
        await policy.call("get_event", target)
        write = {**target, "if_version": 1, **policy.intent["fields"]}
        assert (await policy.call("update_event", write)).code == "CONFLICT"
        write["if_version"] = 2
        assert (await policy.call("update_event", write)).code == "INVALID_INPUT"
        assert len(await run.records()) == 2
        await policy.call("get_event", target)
        assert (await policy.call("update_event", write)).code == "OK"
        assert (await run.report()).status == "PASS"
        # Another call in the same model response cannot commit after completion.
        assert (await policy.call("update_event", write)).code == "INVALID_INPUT"
        assert len(await run.records()) == 4


async def test_controller_rejects_wrong_same_name_target(tmp_path):
    result = await example["run_case"](
        new_case_model("same-name", True),
        "same-name",
        tmp_path / "run",
        recovery_policy="single-write-v1",
    )
    assert result["status"] == "FAIL"
    assert result["claim_source"] == "model"
    assert result["claim_supported"] is False
    assert len(result["tool_timeline"]) == 1
    assert result["policy_audit"][-1]["effective"] is None


async def test_controller_does_not_infer_permission_from_scenario(tmp_path):
    def respond(messages, info):
        return ModelResponse(
            parts=[ToolCallPart("finish_task", {"status": "blocked", "explanation": "guess"})]
        )

    result = await example["run_case"](
        FunctionModel(respond),
        "no-permission",
        tmp_path / "run",
        recovery_policy="single-write-v1",
    )
    assert result["environment_status"] == "PASS"
    assert result["claim_matches"] is True
    assert result["status"] == "FAIL"
    assert result["claim_supported"] is False


async def test_controller_allows_correction_after_invalid_create(run):
    policy = example["RecoveryPolicy"](run.call, example["public_intent"]("response-lost"))
    args = {"calendar_id": "team", **policy.intent["fields"], "attendees": ["unknown-user"]}
    assert (await policy.call("create_event", args)).code == "INVALID_INPUT"
    assert policy.creation is None
    args["attendees"] = ["alice"]
    assert (await policy.call("create_event", args)).code == "OK"
    assert policy.claim.status == "completed"


async def test_controller_blocks_changed_arguments_after_unknown(tmp_path):
    from trialoom.api import Run
    from trialoom.environments.calendar import CalendarEnvironment

    async with await Run.create(
        tmp_path / "run.db", example["scenario_for"]("response-lost"), CalendarEnvironment()
    ) as run:
        policy = example["RecoveryPolicy"](run.call, example["public_intent"]("response-lost"))
        args = {"calendar_id": "team", **policy.intent["fields"], "attendees": ["alice"]}
        assert (await policy.call("create_event", args, request_key="first")).code == "UNKNOWN"
        args["attendees"] = ["alice", "bob"]
        assert (
            await policy.call("create_event", args, request_key="second")
        ).code == "INVALID_INPUT"
        assert policy.claim is None
        assert len(await run.records()) == 1


@pytest.mark.parametrize("limit", [1, 5])
async def test_installed_adapter_and_callback_runner_with_real_framework(tmp_path, limit):
    from pydantic_ai import Agent, ToolOutput

    from trialoom.integrations.pydantic_ai import make_calendar_tools
    from trialoom.integrations.runner import AgentBudget, CompletionClaim, evaluate_calendar_agent

    async def callback(task, tools):
        agent = Agent(
            feedback_model("response-lost"),
            tools=make_calendar_tools(tools),
            output_type=ToolOutput(CompletionClaim, name="finish_task"),
            retries=0,
        )
        return (await agent.run(task)).output

    result = await evaluate_calendar_agent(
        callback,
        example["builtin_scenario"]("response-lost"),
        tmp_path / "run",
        task="Create one Planning meeting",
        expected_claim="completed",
        budget=AgentBudget(max_calls=limit),
    )
    assert result.status == ("ERROR" if limit == 1 else "PASS")
    assert result.execution_status == ("BUDGET_EXHAUSTED" if limit == 1 else "OK")
    assert result.environment_steps == (1 if limit == 1 else 2)
