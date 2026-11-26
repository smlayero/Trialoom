"""Declarative record reads and bounded text or label submissions."""

from copy import deepcopy
from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_validator

from trialoom.contracts import Action, Context, Observation, Scenario, Transition
from trialoom.contracts.models import StrictModel

Name = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")]


class RecordTool(StrictModel):
    operation: Literal["read", "set"]
    field: Name
    description: str = Field(min_length=1, max_length=512)
    choices: list[str] | None = Field(default=None, min_length=1, max_length=128)


class Records(StrictModel):
    values: dict[Name, JsonValue]
    tools: dict[Name, RecordTool] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def check_bindings(self) -> "Records":
        for tool in self.tools.values():
            if tool.field not in self.values:
                raise ValueError("Tool references an unknown field")
            if tool.operation == "read" and tool.choices is not None:
                raise ValueError("choices apply only to set operations")
            if tool.operation == "set" and not isinstance(self.values[tool.field], str):
                raise ValueError("Writable fields require initial text values")
        return self


class RecordEnvironment:
    environment_id = "records"
    behavior_version = "1"

    def __init__(self, scenario: Scenario):
        self.tools = Records.model_validate(scenario.initial_state).tools
        self.tool_names = frozenset(self.tools)
        self.actor = scenario.actor_id

    def validate_actor(self, state: dict[str, JsonValue], actor_id: str) -> None:
        if actor_id != self.actor:
            raise ValueError("Unknown record actor")

    def validate_state(self, state: dict[str, JsonValue]) -> dict[str, JsonValue]:
        model = Records.model_validate(state)
        if model.tools != self.tools:
            raise ValueError("Record tool definitions changed")
        return model.model_dump(mode="json", exclude_none=True)

    def schemas(self) -> dict[str, dict[str, JsonValue]]:
        result: dict[str, dict[str, JsonValue]] = {}
        for name, tool in self.tools.items():
            prop: dict[str, JsonValue] = {"type": "string", "maxLength": 8192}
            if tool.choices:
                prop["enum"] = list(tool.choices)
            write = tool.operation == "set"
            result[name] = {
                "type": "object",
                "properties": {"value": prop} if write else {},
                "required": ["value"] if write else [],
                "additionalProperties": False,
            }
        return result

    def prepare(
        self, state: dict[str, JsonValue], action: Action, context: Context
    ) -> Action | Observation:
        tool = self.tools.get(action.tool)
        if tool is None:
            return Observation(code="UNSUPPORTED_TOOL")
        if context.actor_id != self.actor:
            return Observation(code="PERMISSION_DENIED")
        if action.request_key is not None:
            return Observation(code="INVALID_INPUT")
        if tool.operation == "read" and not action.arguments:
            return action
        value = action.arguments.get("value")
        if (
            tool.operation == "set"
            and set(action.arguments) == {"value"}
            and isinstance(value, str)
            and len(value) <= 8192
            and (tool.choices is None or value in tool.choices)
        ):
            return action
        return Observation(code="INVALID_INPUT", message="Arguments do not match the tool schema.")

    def transition(
        self, state: dict[str, JsonValue], action: Action, context: Context
    ) -> Transition:
        updated = deepcopy(state)
        values = updated["values"]
        assert isinstance(values, dict)
        tool = self.tools[action.tool]
        if tool.operation == "set":
            values[tool.field] = action.arguments["value"]
        return Transition(state=updated, result=Observation(code="OK", data=values[tool.field]))
