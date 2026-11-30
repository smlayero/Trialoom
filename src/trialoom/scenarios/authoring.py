"""Offline calendar scenario scaffolding and preflight checks; never execute actions."""

import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from trialoom.contracts import Action, Scenario
from trialoom.contracts.json import resolve
from trialoom.contracts.models import ExternalEvent, Fault, StrictModel
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.environments.calendar.models import TOOL_MODELS, CalendarState
from trialoom.scenarios import builtin_actions, builtin_scenario, parse_actions


class Issue(StrictModel):
    severity: Literal["error", "warning"]
    path: str
    message: str


class ValidationReport(StrictModel):
    status: Literal["VALID", "INVALID"] = "VALID"
    issues: list[Issue] = Field(default_factory=list)

    def add(self, path: str, message: str, *, warning: bool = False) -> None:
        self.issues.append(
            Issue(severity="warning" if warning else "error", path=path, message=message)
        )
        if not warning:
            self.status = "INVALID"

    def model_errors(self, prefix: str, error: ValidationError) -> None:
        for item in error.errors(include_input=False, include_context=False, include_url=False):
            suffix = "/".join(str(p).replace("~", "~0").replace("/", "~1") for p in item["loc"])
            self.add(f"{prefix}/{suffix}" if suffix else prefix, item["msg"])


def calendar_scenario_schema() -> dict[str, object]:
    """Compose editor schemas without changing the runtime scenario representation."""
    schema = Scenario.model_json_schema()
    state = CalendarState.model_json_schema()
    schema.setdefault("$defs", {}).update(state.pop("$defs", {}))
    schema["properties"]["initial_state"] = state
    schema["properties"]["environment_id"] = {"const": "calendar", "type": "string"}
    schema["properties"]["behavior_version"] = {"const": "0.1", "type": "string"}
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "Trialoom calendar scenario"
    return schema


def create_scenario_project(template: str, output: Path, *, scenario_id: str) -> None:
    """Create a new editable bundle. Existing directories are never reused."""
    scenario = builtin_scenario(template)
    scenario.scenario_id = scenario_id
    scenario = Scenario.model_validate(scenario.model_dump(mode="json"))
    actions = [action.model_dump(mode="json") for action in builtin_actions(template)]
    files = {
        "scenario.json": scenario.model_dump_json(indent=2),
        "actions.json": json.dumps(actions, ensure_ascii=False, indent=2),
        "scenario.schema.json": json.dumps(
            calendar_scenario_schema(), ensure_ascii=False, indent=2
        ),
        "README.md": (
            "# 自定义日历场景\n\n"
            f"来源模板：`{template}`。在此目录执行：\n\n"
            "```powershell\n"
            "trialoom scenario validate scenario.json --actions actions.json\n"
            "trialoom run scenario.json --actions actions.json\n"
            "```\n\n"
            "修改 scenario.json 的 task、initial_state、faults、events 和 assertions。\n"
            "actions.json 是参考动作，不是 agent；修改目标后请同步调整它。\n"
            "task 是文字说明，验收以 assertions 为准；不要只修改任务描述。\n"
            "校验 VALID 仅代表静态配置通过，不保证动作能完成任务。\n"
            "时间使用 UTC 整秒，如 2026-10-23T11:00:00Z。\n"
            "外部事件需要 format_version 为 2。\n"
            "编辑器可将 scenario.json 关联到 scenario.schema.json；"
            "不要向场景添加 $schema 字段。\n"
            "JSON Schema 只提供结构提示，跨字段和引用检查请使用 validate。\n"
            "接入真实 agent 时通过 load_scenario 加载场景并传给 evaluate_calendar_agent；"
            "只向 agent 提供公开任务和工具，不提供场景中的隐藏验收与故障。\n"
        ),
    }
    output.mkdir(parents=True, exist_ok=False)
    for name, content in files.items():
        with (output / name).open("x", encoding="utf-8") as stream:
            stream.write(content + "\n")


def validate_scenario_file(path: Path, *, actions_path: Path | None = None) -> ValidationReport:
    report = ValidationReport()
    try:
        scenario = Scenario.model_validate_json(path.read_text(encoding="utf-8-sig"))
    except ValidationError as exc:
        report.model_errors("scenario", exc)
        return report
    except (OSError, UnicodeError) as exc:
        report.add("scenario", str(exc))
        return report

    return validate_calendar_scenario(scenario, actions_path=actions_path)


def validate_calendar_scenario(
    scenario: Scenario, *, actions_path: Path | None = None
) -> ValidationReport:
    report = ValidationReport()
    environment = CalendarEnvironment()
    if scenario.environment_id != environment.environment_id:
        report.add("scenario/environment_id", "Expected calendar.")
    if scenario.behavior_version != environment.behavior_version:
        report.add("scenario/behavior_version", f"Expected {environment.behavior_version}.")
    try:
        state = CalendarState.model_validate(scenario.initial_state)
    except ValidationError as exc:
        report.model_errors("scenario/initial_state", exc)
        state = None
    if state is not None:
        if scenario.actor_id not in state.users:
            report.add("scenario/actor_id", "Actor is not an initial-state user.")
        for index, event in enumerate(scenario.events):
            if event.actor_id not in state.users:
                report.add(
                    f"scenario/events/{index}/actor_id", "Actor is not an initial-state user."
                )

    for index, fault in enumerate(scenario.faults):
        if fault.tool not in TOOL_MODELS:
            report.add(f"scenario/faults/{index}/tool", "Unsupported trigger tool.")
    for index, event in enumerate(scenario.events):
        if event.tool not in TOOL_MODELS:
            report.add(f"scenario/events/{index}/tool", "Unsupported trigger tool.")
        _check_action(event.action, f"scenario/events/{index}/action", report)

    for index, assertion in enumerate(scenario.assertions):
        if assertion.kind == "tool_order":
            for field in ("before", "after"):
                if getattr(assertion, field) not in TOOL_MODELS:
                    report.add(f"scenario/assertions/{index}/{field}", "Unsupported tool.")
            continue
        location = f"scenario/assertions/{index}/path"
        try:
            value = resolve(scenario.initial_state, assertion.path)
        except (KeyError, IndexError):
            report.add(
                location,
                "Path is missing from initial_state. Check spelling or create it during execution.",
                warning=assertion.kind != "unchanged",
            )
        else:
            if assertion.kind == "count" and not isinstance(value, (dict, list)):
                report.add(location, "count requires an object or array.")

    if actions_path is not None:
        try:
            actions = parse_actions(actions_path.read_text(encoding="utf-8-sig"))
        except ValidationError as exc:
            report.model_errors("actions", exc)
        except (OSError, UnicodeError) as exc:
            report.add("actions", str(exc))
        else:
            for index, action in enumerate(actions):
                _check_action(action, f"actions/{index}", report)
            counts = Counter(action.tool for action in actions)
            plans: list[tuple[str, Sequence[Fault | ExternalEvent]]] = [
                ("faults", scenario.faults),
                ("events", scenario.events),
            ]
            for category, triggers in plans:
                for index, trigger in enumerate(triggers):
                    if counts[trigger.tool] < trigger.call:
                        report.add(
                            f"scenario/{category}/{index}/call",
                            "Trigger is unreachable in the supplied action sequence.",
                            warning=True,
                        )
    return report


def _check_action(action: Action, path: str, report: ValidationReport) -> None:
    model = TOOL_MODELS.get(action.tool)
    if model is None:
        report.add(f"{path}/tool", "Unsupported tool.")
        return
    if action.request_key is not None and action.tool != "create_event":
        report.add(f"{path}/request_key", "Only create_event accepts request_key.")
    try:
        model.model_validate(action.arguments)
    except ValidationError as exc:
        report.model_errors(f"{path}/arguments", exc)
