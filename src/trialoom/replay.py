"""Host-only deterministic action replay; no model or source-run writes."""

import asyncio
from pathlib import Path
from typing import Literal

from pydantic import JsonValue

from trialoom.api import Run
from trialoom.contracts import Environment, RunSnapshot, StepRecord
from trialoom.contracts.models import Checkpoint, StrictModel
from trialoom.reporting import export_run
from trialoom.reporting.agent import Change, change_table, code, state_changes
from trialoom.snapshots import write_checkpoint
from trialoom.verification import verify


class ReplayChange(StrictModel):
    path: str
    expected_present: bool
    expected: JsonValue
    actual_present: bool
    actual: JsonValue


class Divergence(StrictModel):
    scope: Literal["step", "runtime"]
    step: int
    changes: list[ReplayChange]


class ReplayIdentity(StrictModel):
    run_id: str
    package_version: str
    implementation: str

    @classmethod
    def from_snapshot(cls, snapshot: RunSnapshot) -> "ReplayIdentity":
        return cls(
            run_id=snapshot.run_id,
            package_version=snapshot.package_version,
            implementation=snapshot.implementation,
        )


class ReplayReport(StrictModel):
    format_version: Literal[1] = 1
    status: Literal["MATCH", "DIVERGED", "ERROR"]
    source: ReplayIdentity
    replay: ReplayIdentity
    source_checkpoint_digest: str
    scenario_digest: str
    environment_id: str
    behavior_version: str
    expected_steps: int
    executed_steps: int
    matched_steps: int
    source_verification_status: Literal["PASS", "FAIL", "ERROR"]
    replay_verification_status: Literal["PASS", "FAIL", "ERROR"]
    first_divergence: Divergence | None
    errors: list[str]


def step_payload(record: StepRecord) -> dict[str, JsonValue]:
    # Diagnostic exception text is host implementation detail, not observable behavior.
    result = record.model_dump(mode="json", exclude={"diagnostic"})
    if "events" in result:
        result["events"] = [event.model_dump(exclude={"diagnostic"}) for event in record.events]
    return result


def runtime_payload(snapshot: RunSnapshot) -> dict[str, JsonValue]:
    return {
        "state": snapshot.state,
        "step": snapshot.step,
        "tool_counts": dict(snapshot.tool_counts),
        "fault_hits": list(snapshot.fault_hits),
        "event_hits": list(snapshot.event_hits),
        "idempotency": {
            key: value.model_dump(mode="json") for key, value in snapshot.idempotency.items()
        },
    }


def compare(
    expected: JsonValue, actual: JsonValue, scope: Literal["step", "runtime"], step: int
) -> Divergence | None:
    changes = state_changes(expected, actual)
    if not changes:
        return None
    return Divergence(
        scope=scope,
        step=step,
        changes=[
            ReplayChange(
                path=item.path,
                expected_present=item.before_present,
                expected=item.before,
                actual_present=item.after_present,
                actual=item.after,
            )
            for item in changes
        ],
    )


def render_replay_report(report: ReplayReport) -> str:
    lines = [
        f"# 行为重放：{report.status}",
        "",
        "仅供宿主诊断；含隐藏状态和外部事件证据，不得作为模型输入。",
        "",
        "MATCH 表示记录动作的环境行为一致，不表示业务任务成功、模型可复现或源码相同。",
        "遇到首个分歧或执行错误即停止；未执行的后续动作未得到验证。",
        "",
        f"历史步骤 {report.expected_steps}；已执行 {report.executed_steps}；"
        f"步骤证据一致 {report.matched_steps}。",
        "",
        f"历史业务判定 {report.source_verification_status}；"
        f"重放当前位置业务判定 {report.replay_verification_status}。",
        "",
        "| 来源 | run_id | 包版本 | 实现标识 |",
        "| --- | --- | --- | --- |",
    ]
    for label, identity in (("历史", report.source), ("重放", report.replay)):
        lines.append(
            f"| {label} | {code(identity.run_id)} | {code(identity.package_version)} | "
            f"{code(identity.implementation)} |"
        )
    lines += [
        "",
        f"原始 checkpoint SHA-256：{code(report.source_checkpoint_digest)}。",
        "摘要用于定位输入，不是签名。未识别或 dirty 的实现标识不能证明源码精确一致。",
        "",
    ]
    if report.first_divergence:
        first = report.first_divergence
        lines += [
            f"## 首个分歧：{first.scope} / 步骤 {first.step}",
            "",
            "下表修改前为历史预期，修改后为重放实际值。runtime 比较在所有步骤之后进行。",
            "",
            *change_table(
                [
                    Change(c.path, c.expected_present, c.expected, c.actual_present, c.actual)
                    for c in first.changes
                ]
            ),
        ]
    if report.errors:
        lines += ["## 执行错误", "", *(f"- {code(error)}" for error in report.errors), ""]
    lines += [
        "## 证据",
        "",
        "[原始快照](source-checkpoint.json) · [逐步证据](steps.jsonl) · "
        "[业务判定](report.json) · [机器可读重放报告](replay.json)",
        "",
        "重放数据库为 run.sqlite3。正常结束时另存 checkpoint.json；"
        "内部错误导致证据不完整时可能无法生成该快照。",
        "",
    ]
    return "\n".join(lines)


async def replay_checkpoint(
    checkpoint: Checkpoint,
    output: Path,
    environment: Environment,
    *,
    implementation: str = "development-unidentified",
) -> ReplayReport:
    """Replay a complete recorded prefix into a new run; stop at the first divergence.

    Validate source structure without applying the new environment's prepare to old
    successful writes: changed validation behavior must be observable during replay.
    Existing output directories are rejected. Source evidence is never modified.
    """
    checkpoint = Checkpoint.model_validate(checkpoint.model_dump(mode="json"))
    source = checkpoint.snapshot
    Run._check_environment(source.scenario, environment)
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=False)
    write_checkpoint(output / "source-checkpoint.json", checkpoint)
    source_report = verify(source, checkpoint.records)
    divergence = None
    matched = 0
    errors: list[str] = []
    async with await Run.create(
        output / "run.sqlite3", source.scenario, environment, implementation=implementation
    ) as run:
        for expected in checkpoint.records:
            await run.execute(expected.action)
            actual = (await run.records())[-1]
            divergence = compare(
                step_payload(expected), step_payload(actual), "step", expected.step
            )
            if divergence is None:
                matched += 1
            if actual.actual.code in {"ERROR", "UNSUPPORTED_TOOL"} or any(
                event.actual.code != "OK" for event in actual.events
            ):
                errors.append(f"step {actual.step}: replay execution failed")
            if divergence or errors:
                break
        snapshot = await run.snapshot()
        if divergence is None and not errors:
            divergence = compare(
                runtime_payload(source), runtime_payload(snapshot), "runtime", snapshot.step
            )
        records = await run.records()
        report = await run.report()
        if source_report.status == "ERROR":
            errors.append("source evidence contains execution or verification errors")
        if report.status == "ERROR":
            errors.extend(report.errors)
        export_run(output, report, records)
        try:
            await run.save_checkpoint(output / "checkpoint.json")
        except ValueError as exc:
            errors.append(f"replay checkpoint validation failed: {exc}")
        result = ReplayReport(
            status="ERROR" if errors else "DIVERGED" if divergence else "MATCH",
            source=ReplayIdentity.from_snapshot(source),
            replay=ReplayIdentity.from_snapshot(snapshot),
            source_checkpoint_digest=checkpoint.content_digest,
            scenario_digest=source.scenario_digest,
            environment_id=source.scenario.environment_id,
            behavior_version=source.scenario.behavior_version,
            expected_steps=source.step,
            executed_steps=snapshot.step,
            matched_steps=matched,
            source_verification_status=source_report.status,
            replay_verification_status=report.status,
            first_divergence=divergence,
            errors=errors,
        )
    (output / "replay.json").write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (output / "replay.md").write_text(render_replay_report(result), encoding="utf-8")
    return result
