"""Host-only agent diagnostics. No model SDK or model calls are needed."""

import html
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import JsonValue, ValidationError

from trialoom.contracts.json import canonical_json, digest, resolve
from trialoom.contracts.models import Action, Observation, StepRecord


@dataclass(frozen=True)
class Change:
    path: str
    before_present: bool
    before: JsonValue
    after_present: bool
    after: JsonValue


def state_changes(before: JsonValue, after: JsonValue, path: str = "") -> list[Change]:
    """Compare JSON objects recursively; arrays are one value, not shifting indices."""
    if canonical_json(before) == canonical_json(after):
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        changes = []
        for key in sorted(before.keys() | after.keys()):
            child = path + "/" + key.replace("~", "~0").replace("/", "~1")
            if key not in before or key not in after:
                changes.append(
                    Change(child, key in before, before.get(key), key in after, after.get(key))
                )
            else:
                changes.extend(state_changes(before[key], after[key], child))
        return changes
    return [Change(path, True, before, True, after)]


def code(value: object, *, as_json: bool = False) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True) if as_json else str(value)
    escaped = html.escape(text, quote=True).replace("|", "&#124;").replace("`", "&#96;")
    return "<code>" + escaped.replace("\n", "&#10;").replace("\r", "&#13;") + "</code>"


def change_table(changes: list[Change]) -> list[str]:
    if not changes:
        return ["无变化。", ""]
    lines = ["| JSON Pointer | 修改前 | 修改后 |", "| --- | --- | --- |"]
    for item in changes:
        before = code(item.before, as_json=True) if item.before_present else "（不存在）"
        after = code(item.after, as_json=True) if item.after_present else "（不存在）"
        lines.append(f"| {code(item.path)} | {before} | {after} |")
    return [*lines, ""]


def host_steps(summary: Mapping[str, Any], records: Sequence[StepRecord]) -> set[int]:
    """Accept only the example's explicitly recorded and corroborated host writes."""
    result = set()
    for event in summary.get("host_events", []):
        step = event["write_step"]
        read = event["read_step"]
        if type(step) is not int or type(read) is not int or not 1 <= read < step <= len(records):
            raise ValueError("invalid host step")
        record = records[step - 1]
        args = record.action.arguments
        if (
            step in result
            or event["kind"] != "competing-writer"
            or step != read + 1
            or records[read - 1].action.tool not in {"get_event", "list_events"}
            or record.actor_id != event["actor_id"]
            or record.action.tool != "update_event"
            or args.get("event_id") != event["event_id"]
            or args.get("if_version") != event["version_before"]
            or record.actual.code != "OK"
            or not isinstance(record.actual.data, dict)
            or record.actual.data.get("version") != event["version_after"]
        ):
            raise ValueError("host event does not match environment evidence")
        result.add(step)
    return result


def correlate(
    audit: list[dict[str, Any]], records: Sequence[StepRecord], hosts: set[int]
) -> list[tuple[int | None, int | None]]:
    """Pair by complete ordered action AND public receipt; never fuzzy-match tools."""
    timeline: list[tuple[int | None, int | None]] = []
    position = 0
    for index, entry in enumerate(audit):
        Action.model_validate(entry["proposal"])
        observation = Observation.model_validate(entry["observation"])
        if entry["effective"] is None:
            if observation.code != "INVALID_INPUT":
                raise ValueError("unrecognized blocked proposal")
            timeline.append((index, None))
            continue
        action = Action.model_validate(entry["effective"])
        if position >= len(records):
            raise ValueError("audit has an extra environment call")
        row = records[position]
        if canonical_json(action.model_dump()) != canonical_json(row.action.model_dump()) or (
            canonical_json(observation.model_dump()) != canonical_json(row.observation.model_dump())
        ):
            raise ValueError("audit action or receipt does not match the next environment step")
        timeline.append((index, position))
        position += 1
        while position < len(records) and records[position].step in hosts:
            timeline.append((None, position))
            position += 1
    if position != len(records):
        raise ValueError("environment has unpaired calls")
    return timeline


def path_changed_steps(path: str, records: Sequence[StepRecord]) -> list[int]:
    def value(state: JsonValue) -> tuple[bool, str]:
        try:
            return True, canonical_json(resolve(state, path))
        except (KeyError, IndexError, TypeError):
            return False, ""

    return [row.step for row in records if len({value(state) for state in row.states()}) > 1]


def render_agent_report(summary: Mapping[str, Any], records: Sequence[StepRecord]) -> str:
    """Render derived evidence, preserving verdicts and marking incomplete correlations."""
    for index, record in enumerate(records):
        if record.step != index + 1:
            raise ValueError("environment steps must be contiguous and start at 1")
        if index and canonical_json(records[index - 1].state_after) != canonical_json(
            record.state_before
        ):
            raise ValueError("environment state history is discontinuous")
    audit = summary.get("policy_audit", [])
    hosts: set[int] = set()
    warning = None
    timeline: list[tuple[int | None, int | None]] = [(None, index) for index in range(len(records))]
    try:
        hosts = host_steps(summary, records)
        if audit:
            timeline = correlate(audit, records, hosts)
    except (ValueError, KeyError, TypeError, ValidationError):
        warning = "审计或宿主来源无法完整关联；以下分开展示，未推测提议与环境步骤的对应关系。"
        hosts = set()
    fingerprint = digest({"summary": dict(summary), "records": [r.model_dump() for r in records]})
    support = (
        summary.get("claim_supported", "旧记录未标注")
        if summary.get("recovery_policy", "none") != "none"
        else "未启用策略，不适用"
    )
    lines = [
        f"# Agent 运行差异：{code(summary.get('scenario', '未知'))}",
        "",
        "本报告仅供宿主诊断，含 agent 不可见的真实结果与状态；不得作为模型输入。",
        "",
        "## 结果",
        "",
        "| 项目 | 值 |",
        "| --- | --- |",
        f"| 总结果 | {code(summary.get('status'))} |",
        f"| 执行状态 | {code(summary.get('execution_status'))} |",
        f"| 环境断言 | {code(summary.get('environment_status'))} |",
        f"| 模型 | {code(summary.get('model'))} |",
        f"| 恢复策略 | {code(summary.get('recovery_policy', 'none'))} |",
        f"| 最终声明 | {code(summary.get('claim'), as_json=True)} |",
        f"| 预期声明 / 是否匹配 | {code(summary.get('expected_claim'))} / "
        f"{code(summary.get('claim_matches'))} |",
        f"| 声明来源 | {code(summary.get('claim_source', '旧记录未标注'))} |",
        f"| 原模型声明 | {code(summary.get('model_claim', '旧记录未单列'), as_json=True)} |",
        f"| 策略声明证据检查 | {code(support)} |",
        f"| 用量 | {code(summary.get('usage'), as_json=True)} |",
        "",
        "执行预算耗尽、环境断言失败与声明错误是不同结果；此报告不重新判分。",
        "",
        "## 失败断言",
        "",
    ]
    failures = summary.get("failed_checks", [])
    if not failures:
        lines += ["摘要未记录失败断言；不代表 agent 已完成任务。", ""]
    for check in failures:
        lines += [
            f"- 路径 {code(check['path'])}：预期 {code(check['expected'], as_json=True)}；"
            f"实际 {code(check['actual'], as_json=True)}；"
            f"该路径发生变化的环境步骤 {code(path_changed_steps(check['path'], records))}。",
        ]
    repeats = summary.get("create_retries_after_observed_success", [])
    lines += ["", f"成功回执后仍重复创建的步骤：{code(repeats)}。", "", "## 时间线", ""]
    lines += [
        "按环境提交顺序排列；A 编号代表策略审计，S 编号代表环境步骤，不表示回执送达时间。",
        "",
    ]
    if warning:
        lines += [warning, ""]
    elif not audit:
        lines += ["没有独立策略审计；环境收到的参数不被冒充为模型原始提议。", ""]
    if not timeline:
        lines += ["没有环境调用或策略审计。", ""]
    for audit_index, record_index in timeline:
        row = records[record_index] if record_index is not None else None
        if audit_index is not None:
            entry = audit[audit_index]
            label = f"S{row.step}" if row else "未进入环境"
            lines += [f"### A{audit_index + 1} · {label}", ""]
            lines += [f"模型提议：{code(entry['proposal'], as_json=True)}", ""]
            lines += [f"策略干预：{code(entry.get('interventions', []), as_json=True)}", ""]
            if row:
                lines += ["提议 → 实际调用的参数差异：", ""]
                lines += change_table(state_changes(entry["proposal"], entry["effective"]))
            else:
                lines += [
                    "控制器拦截，未提交环境；无环境步骤，不能声称环境执行成功。",
                    "",
                    f"公开反馈：{code(entry['observation'], as_json=True)}",
                    "",
                ]
        elif row:
            source = "宿主并发写入" if row.step in hosts else "环境调用（无独立提议关联）"
            lines += [f"### S{row.step} · {source}", ""]
        if row:
            for index, event in enumerate(row.events, 1):
                lines += [
                    f"#### S{row.step}.E{index} · 外部事件 {code(event.id)}",
                    "",
                    f"执行者：{code(event.actor_id)}；调用前触发；回执仅供宿主诊断。",
                    "",
                    f"事件调用：{code(event.action.model_dump(), as_json=True)}",
                    "",
                    f"事件结果：{code(event.actual.model_dump(), as_json=True)}",
                    "",
                    *change_table(state_changes(event.state_before, event.state_after)),
                ]
            lines += [f"环境收到：{code(row.action.model_dump(), as_json=True)}", ""]
            visibility = "宿主调用的回执，未提供给 agent" if row.step in hosts else "公开观察"
            lines += [
                f"{visibility}：{code(row.observation.code)}；"
                f"宿主真实结果：{code(row.actual.code)}；故障：{code(row.fault)}。",
                "",
            ]
            if row.observation.message:
                lines += [f"回执说明：{code(row.observation.message)}", ""]
            if row.observation.data is not None:
                lines += [f"回执数据：{code(row.observation.data, as_json=True)}", ""]
            if row.observation.code != row.actual.code:
                lines += ["观察与真实结果不同，不能用宿主已知的成功替代 agent 当时的未知。", ""]
            lines += [
                "实际状态变化：",
                "",
                *change_table(state_changes(row.agent_state_before, row.state_after)),
            ]
    if warning and audit:
        lines += ["## 未关联的策略审计", ""]
        for index, entry in enumerate(audit):
            lines += [f"### A{index + 1}", "", code(entry, as_json=True), ""]
    lines += [
        "## 证据",
        "",
        "来源：result.json 与 steps.jsonl。原文件未被此渲染器修改。",
        "",
        f"输入内容 SHA-256：{code(fingerprint)}。摘要用于定位输入版本，不是签名或真实性证明。",
        "",
    ]
    return "\n".join(lines)
