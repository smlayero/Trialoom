"""Named goals and explicit business gates over authoritative host evidence."""

from collections import defaultdict
from fractions import Fraction
from typing import Literal

from pydantic import Field, model_validator

from trialoom.contracts import Scenario, StepRecord
from trialoom.contracts.json import canonical_json, digest, resolve
from trialoom.contracts.models import StrictModel
from trialoom.verification import RunReport
from trialoom.verification.verifier import CheckResult

Decision = Literal["MET", "NOT_MET", "INSUFFICIENT_EVIDENCE"]
MAX_ASSESSMENT_SPACES = 1000


class Goal(StrictModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=256)
    checks: list[int] = Field(min_length=1)
    weight: int = Field(default=1, ge=1, le=10000)
    critical: bool = False


class Rubric(StrictModel):
    goals: list[Goal] = Field(min_length=1)
    minimum_score: float = Field(default=100.0, ge=0, le=100)
    minimum_runs: int = Field(default=1, ge=1, le=10000)
    minimum_success_rate: float = Field(default=1.0, ge=0, le=1)

    @model_validator(mode="after")
    def unique_goals(self) -> "Rubric":
        indices = [i for goal in self.goals for i in goal.checks]
        if len({g.id for g in self.goals}) != len(self.goals):
            raise ValueError("Goal IDs must be unique")
        if any(i < 0 for i in indices) or len(set(indices)) != len(indices):
            raise ValueError("Each assertion must belong to exactly one goal")
        return self

    def check(self, scenario: Scenario) -> None:
        # Validate new runs without breaking deserialization of historical reports.
        if self.minimum_runs > MAX_ASSESSMENT_SPACES:
            raise ValueError(
                f"scoring/minimum_runs: 每条流程最多汇总 {MAX_ASSESSMENT_SPACES} 个样本，"
                "请降低最低测试次数"
            )
        if {i for goal in self.goals for i in goal.checks} != set(range(len(scenario.assertions))):
            raise ValueError("Goals must cover every scenario assertion exactly once")

    @classmethod
    def default(cls, scenario: Scenario) -> "Rubric":
        return cls(
            goals=[
                Goal(
                    id=f"check-{i}",
                    name=(
                        f"{check.before} → {check.after}"
                        if check.kind == "tool_order"
                        else f"{check.kind} {check.path or '/'}"
                    )[:256],
                    checks=[i],
                )
                for i, check in enumerate(scenario.assertions)
            ]
        )


class Evidence(StrictModel):
    check: CheckResult
    changed_steps: list[int]


class GoalResult(StrictModel):
    id: str
    name: str
    weight: int
    critical: bool
    passed: bool
    evaluated: bool
    evidence: list[Evidence]


class Assessment(StrictModel):
    format_version: Literal[1] = 1
    run_id: str
    scenario: str
    scenario_digest: str
    contract_digest: str
    agent_name: str
    rubric: Rubric
    score: float
    earned_weight: int
    total_weight: int
    qualified: bool
    execution_status: str
    claim_matches: bool
    environment_status: str
    blockers: list[str]
    goals: list[GoalResult]


def goal_grade(
    earned: int, total: int, minimum_score: float, critical_failed: bool
) -> tuple[float, list[str]]:
    exact_score = Fraction(100 * earned, total)
    blockers = []
    if critical_failed:
        blockers.append("critical_goal")
    if exact_score < Fraction(str(minimum_score)):
        blockers.append("score")
    return round(float(exact_score), 2), blockers


def assess_run(
    report: RunReport,
    records: list[StepRecord],
    rubric: Rubric,
    *,
    execution_status: str,
    claim_matches: bool,
    expected_claim: str,
    agent_name: str,
) -> Assessment:
    by_index = {check.index: check for check in report.checks}
    goals = []
    for goal in rubric.goals:
        evidence = []
        for index in goal.checks:
            check = by_index.get(index)
            if check is None:
                # An evaluator error must not silently remove an author's requirement.
                check = CheckResult(
                    index=index,
                    kind="unknown",
                    path="",
                    passed=False,
                    message="No check result is available.",
                )
            changed = []
            if check.kind != "tool_order":
                for record in records:
                    try:
                        before = canonical_json(resolve(record.state_before, check.path))
                        if any(
                            canonical_json(resolve(state, check.path)) != before
                            for state in record.states()
                        ):
                            changed.append(record.step)
                    except (KeyError, IndexError):
                        changed.append(record.step)
            evidence.append(Evidence(check=check, changed_steps=changed))
        goals.append(
            GoalResult(
                id=goal.id,
                name=goal.name,
                weight=goal.weight,
                critical=goal.critical,
                passed=all(e.check.passed for e in evidence),
                evaluated=all(index in by_index for index in goal.checks),
                evidence=evidence,
            )
        )
    earned = sum(g.weight for g in goals if g.passed)
    total = sum(g.weight for g in goals)
    score, goal_blockers = goal_grade(
        earned,
        total,
        rubric.minimum_score,
        any(g.critical and g.evaluated and not g.passed for g in goals),
    )
    blockers = []
    if execution_status != "OK":
        blockers.append("execution")
    if report.status == "ERROR":
        blockers.append("environment_error")
    if not claim_matches:
        blockers.append("completion_claim")
    blockers.extend(goal_blockers)
    return Assessment(
        run_id=report.run_id,
        scenario=report.scenario_id,
        scenario_digest=report.scenario_digest,
        contract_digest=digest(
            {
                "scoring_version": 1,
                "scenario": report.scenario_digest,
                "rubric": rubric.model_dump(mode="json"),
                "expected_claim": expected_claim,
            }
        ),
        agent_name=agent_name,
        rubric=rubric,
        score=score,
        earned_weight=earned,
        total_weight=total,
        qualified=not blockers,
        execution_status=execution_status,
        claim_matches=claim_matches,
        environment_status=report.status,
        blockers=blockers,
        goals=goals,
    )


def aggregate(assessments: list[Assessment]) -> dict[str, object]:
    if len({a.run_id for a in assessments}) != len(assessments):
        raise ValueError("Duplicate run evidence cannot increase the sample size")
    grouped: dict[tuple[str, str], list[Assessment]] = defaultdict(list)
    for item in assessments:
        grouped[(item.contract_digest, item.agent_name)].append(item)
    groups = []
    for (contract, agent), rows in sorted(grouped.items()):
        rubric = rows[0].rubric
        eligible = sum(row.qualified for row in rows)
        critical_failures = sum("critical_goal" in row.blockers for row in rows)
        if critical_failures:
            decision: Decision = "NOT_MET"
        elif len(rows) < rubric.minimum_runs:
            decision = "INSUFFICIENT_EVIDENCE"
        elif Fraction(eligible, len(rows)) < Fraction(str(rubric.minimum_success_rate)):
            decision = "NOT_MET"
        else:
            decision = "MET"
        groups.append(
            {
                "contract_digest": contract,
                "scenario": rows[0].scenario,
                "agent_name": agent,
                "decision": decision,
                "runs": len(rows),
                "qualified_runs": eligible,
                "success_rate": eligible / len(rows),
                "critical_failures": critical_failures,
                "execution_errors": sum(r.execution_status != "OK" for r in rows),
                "rubric": rubric.model_dump(mode="json"),
                "run_ids": [r.run_id for r in rows],
            }
        )
    decisions = {str(g["decision"]) for g in groups}
    overall = (
        "NOT_MET"
        if "NOT_MET" in decisions
        else "INSUFFICIENT_EVIDENCE"
        if not groups or "INSUFFICIENT_EVIDENCE" in decisions
        else "MET"
    )
    return {"decision": overall, "groups": groups}


def render_assessment(assessment: Assessment) -> str:
    def cell(value: object) -> str:
        return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ")

    a = assessment
    blocker_names = {
        "execution": "执行未正常完成",
        "environment_error": "环境验收异常",
        "completion_claim": "完成声明不符合预期",
        "critical_goal": "关键目标失败",
        "score": "得分未达到门槛",
    }
    outcome = "本次达到要求" if a.qualified else "本次未达到要求"
    lines = [
        "# 目标验收报告",
        "",
        f"模型或智能体为 {cell(a.agent_name)}，场景为 {cell(a.scenario)}。",
        f"目标得分为 {a.score}/100，{outcome}。",
        f"完成目标权重合计为 {a.earned_weight}/{a.total_weight}，门槛比较使用未舍入分数。",
        f"执行状态为 {a.execution_status}，完成声明{'符合' if a.claim_matches else '未符合'}预期。",
        f"阻断项为 {'、'.join(blocker_names[item] for item in a.blockers) or '无'}。",
        "",
        "多次运行的业务结论由 minimum_runs、minimum_success_rate 和关键目标共同判定。",
        "",
        "| 目标 | 完成 | 权重 | 关键项 |",
        "| --- | --- | --- | --- |",
    ]
    for goal in a.goals:
        outcome = "已完成" if goal.passed else "未完成" if goal.evaluated else "缺少验收证据"
        lines.append(
            f"| {cell(goal.name)} | {outcome} | {goal.weight} | {'是' if goal.critical else '否'} |"
        )
    lines += [
        "",
        "| 目标 | 检查 | 内容 | 期望 | 实际 | 变化步骤 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for goal in a.goals:
        for e in goal.evidence:
            c = e.check
            target = "工具调用顺序" if c.kind == "tool_order" else c.path or "/"
            lines.append(
                f"| {cell(goal.name)} | {c.index} | {cell(target)} "
                f"| {cell(canonical_json(c.expected))} "
                f"| {cell(canonical_json(c.actual))} | {cell(e.changed_steps)} |"
            )
    return "\n".join(lines) + "\n"


def render_summary(data: dict[str, object]) -> str:
    labels = {
        "MET": "达到设定标准",
        "NOT_MET": "未达到设定标准",
        "INSUFFICIENT_EVIDENCE": "证据不足",
    }
    lines = [
        "# 业务验收汇总",
        "",
        labels[str(data["decision"])],
        "",
        "每组依据保存的场景与评分规则以及调用方提供的智能体标识划分。",
        "",
        "| 场景 | 智能体 | 达标运行 | 最低样本数 | 达标比例 / 要求 | 关键失败次数 | 结论 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    groups = data.get("groups", [])
    assert isinstance(groups, list)
    for group in groups:
        rubric = group["rubric"]
        scenario = str(group["scenario"]).replace("|", "\\|").replace("\n", " ")
        agent = str(group["agent_name"]).replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {scenario} | {agent} | {group['qualified_runs']}/{group['runs']} "
            f"| {rubric['minimum_runs']} | {group['success_rate']:.2%} / "
            f"{rubric['minimum_success_rate']:.2%} | {group['critical_failures']} "
            f"| {labels[group['decision']]} |"
        )
    for name, title in (("pending", "尚在运行的空间"), ("unscored", "缺少评分证据的空间")):
        unresolved = data.get(name, [])
        assert isinstance(unresolved, list)
        lines.extend(["", f"{title}数量为 {len(unresolved)}。"])
    return "\n".join(lines) + "\n"
