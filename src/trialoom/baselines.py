"""Portable, digest-pinned replay baselines and batch upgrade gates."""

import asyncio
import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Literal, Self

from pydantic import Field, model_validator

from trialoom.contracts import Environment, Scenario
from trialoom.contracts.json import digest
from trialoom.contracts.models import Checkpoint, StrictModel
from trialoom.environments.builtin import builtin_environment
from trialoom.replay import ReplayReport, replay_checkpoint
from trialoom.reporting.agent import code
from trialoom.snapshots import load_checkpoint, write_checkpoint
from trialoom.verification import verify


class BaselineCase(StrictModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")
    checkpoint: str
    content_digest: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def check_path(self) -> Self:
        path = PurePosixPath(self.checkpoint)
        if (
            not self.checkpoint
            or "\\" in self.checkpoint
            or ":" in self.checkpoint
            or path.is_absolute()
            or any(part in {".", "..", ""} for part in self.checkpoint.split("/"))
            or path.suffix != ".json"
        ):
            raise ValueError("checkpoint must be a portable relative JSON path")
        return self


class Baseline(StrictModel):
    format_version: Literal[1] = 1
    name: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    cases: list[BaselineCase] = Field(min_length=1)

    @model_validator(mode="after")
    def check_duplicates(self) -> Self:
        for field in ("id", "checkpoint", "content_digest"):
            values = [getattr(case, field) for case in self.cases]
            if len(values) != len(set(values)):
                raise ValueError(f"duplicate baseline {field}")
        return self


class CaseResult(StrictModel):
    id: str
    status: Literal["MATCH", "DIVERGED", "ERROR"]
    expected_digest: str
    report: ReplayReport | None = None
    error: str | None = None
    directory: str


class BaselineReport(StrictModel):
    format_version: Literal[1] = 1
    name: str
    revision: str
    manifest_digest: str
    status: Literal["MATCH", "DIVERGED", "ERROR"]
    available_cases: list[str]
    selected_cases: list[str]
    complete: bool
    results: list[CaseResult]


def check_source(checkpoint: Checkpoint) -> Checkpoint:
    checkpoint = Checkpoint.model_validate(checkpoint.model_dump(mode="json"))
    if not checkpoint.records:
        raise ValueError("baseline checkpoints must contain at least one recorded action")
    if verify(checkpoint.snapshot, checkpoint.records).status == "ERROR":
        raise ValueError("baseline checkpoint contains environment errors")
    return checkpoint


def create_baseline(
    checkpoints: Sequence[Checkpoint], output: Path, *, name: str, revision: str
) -> Baseline:
    """Validate all inputs before writing; copy evidence without rewriting its format."""
    sources = [check_source(checkpoint) for checkpoint in checkpoints]
    baseline = Baseline(
        name=name,
        revision=revision,
        cases=[
            BaselineCase(
                id=f"case-{index:03d}",
                checkpoint=f"checkpoints/{index:03d}.json",
                content_digest=source.content_digest,
            )
            for index, source in enumerate(sources, 1)
        ],
    )
    output.mkdir(parents=True, exist_ok=False)
    for case, source in zip(baseline.cases, sources, strict=True):
        write_checkpoint(output / case.checkpoint, source)
    # Write manifest last: interrupted exports cannot appear to be complete baselines.
    (output / "baseline.json").write_text(
        baseline.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    return baseline


def load_case(root: Path, case: BaselineCase) -> Checkpoint:
    root = root.resolve()
    path = (root / case.checkpoint).resolve()
    if not path.is_relative_to(root):
        raise ValueError("checkpoint resolves outside the baseline directory")
    checkpoint = load_checkpoint(path)
    if checkpoint.content_digest != case.content_digest:
        raise ValueError("checkpoint differs from the pinned baseline digest")
    return check_source(checkpoint)


def render_baseline_report(report: BaselineReport) -> str:
    lines = [
        f"# 批量重放：{report.status}",
        "",
        f"基线 {code(report.name)} / {code(report.revision)}。",
        f"已选择 {len(report.selected_cases)}/{len(report.available_cases)} 条；"
        f"完整基线覆盖：{report.complete}。",
        "",
        "MATCH 仅表示所选动作轨迹一致，不表示模型完成任务；子集通过不等于全基线通过。",
        "单条分歧或错误不会跳过其他条目；ERROR 优先于 DIVERGED。",
        "",
        "| 条目 | 重放 | 原业务判定 | 首个分歧 | 证据或错误 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in report.results:
        replay = row.report
        first = replay.first_divergence if replay else None
        location = f"{first.scope}:{first.step}" if first else "—"
        evidence = f"[报告]({row.directory}/replay.md)" if replay else code(row.error)
        lines.append(
            f"| {code(row.id)} | {row.status} | "
            f"{replay.source_verification_status if replay else '—'} | {location} | {evidence} |"
        )
    lines += [
        "",
        f"清单 SHA-256：{code(report.manifest_digest)}。",
        "",
        "基线清单副本为 baseline.json，汇总为 summary.json；每条成功读取的源证据保存在对应子目录。",
        "摘要用于定位和检测内容变动，不是签名。报告仅供宿主诊断。",
        "",
    ]
    return "\n".join(lines)


async def run_baseline(
    manifest: Path,
    output: Path,
    environment: Environment | None = None,
    *,
    environment_factory: Callable[[Scenario], Environment] | None = None,
    case_ids: Sequence[str] | None = None,
    implementation: str = "development-unidentified",
) -> BaselineReport:
    """Replay with a fixed engine, or resolve each case independently by default."""
    if environment is not None and environment_factory is not None:
        raise ValueError("Specify either environment or environment_factory")
    resolve = environment_factory if environment_factory is not None else builtin_environment
    baseline = Baseline.model_validate_json(
        await asyncio.to_thread(manifest.read_text, encoding="utf-8")
    )
    available = [case.id for case in baseline.cases]
    if case_ids is not None and (
        not case_ids or len(set(case_ids)) != len(case_ids) or set(case_ids) - set(available)
    ):
        raise ValueError("case selection must be nonempty, unique and present in the baseline")
    selected = [case for case in baseline.cases if case_ids is None or case.id in case_ids]
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=False)
    (output / "baseline.json").write_text(
        baseline.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    results = []
    for index, case in enumerate(selected, 1):
        # Numeric directories avoid platform-specific reserved names in user-supplied IDs.
        directory = f"cases/{index:04d}"
        try:
            source = await asyncio.to_thread(load_case, manifest.parent, case)
            engine = environment if environment is not None else resolve(source.snapshot.scenario)
            replay = await replay_checkpoint(
                source, output / directory, engine, implementation=implementation
            )
            result = CaseResult(
                id=case.id,
                status=replay.status,
                expected_digest=case.content_digest,
                report=replay,
                directory=directory,
            )
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            result = CaseResult(
                id=case.id,
                status="ERROR",
                expected_digest=case.content_digest,
                error=f"{type(exc).__name__}: {exc}",
                directory=directory,
            )
        results.append(result)
    statuses = {row.status for row in results}
    report = BaselineReport(
        name=baseline.name,
        revision=baseline.revision,
        manifest_digest=digest(baseline.model_dump(mode="json")),
        status="ERROR"
        if "ERROR" in statuses
        else "DIVERGED"
        if "DIVERGED" in statuses
        else "MATCH",
        available_cases=available,
        selected_cases=[case.id for case in selected],
        complete=len(selected) == len(available),
        results=results,
    )
    (output / "summary.json").write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (output / "summary.md").write_text(render_baseline_report(report), encoding="utf-8")
    return report
