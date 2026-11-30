from typing import Annotated, Literal, Protocol

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def check_format_type(cls, value: object) -> object:
        if isinstance(value, dict) and "format_version" in value:
            if type(value["format_version"]) is not int:
                raise ValueError("format_version must be an integer")
        return value


class Action(StrictModel):
    tool: str = Field(min_length=1, max_length=128)
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    request_key: str | None = Field(default=None, min_length=1, max_length=256)


Code = Literal[
    "OK",
    "INVALID_INPUT",
    "PERMISSION_DENIED",
    "NOT_FOUND",
    "CONFLICT",
    "TEMPORARY_FAILURE",
    "UNKNOWN",
    "UNSUPPORTED_TOOL",
    "ERROR",
]


class Observation(StrictModel):
    code: Code
    data: JsonValue = None
    message: str = ""


class Context(StrictModel):
    actor_id: str
    now: str
    step: int


class Transition(StrictModel):
    state: dict[str, JsonValue]
    result: Observation


class Environment(Protocol):
    environment_id: str
    behavior_version: str
    tool_names: frozenset[str]

    def validate_state(self, state: dict[str, JsonValue]) -> dict[str, JsonValue]: ...

    def validate_actor(self, state: dict[str, JsonValue], actor_id: str) -> None: ...

    def prepare(
        self, state: dict[str, JsonValue], action: Action, context: Context
    ) -> Action | Observation:
        """Normalize input and check permission before any injected fault."""
        ...

    def transition(
        self, state: dict[str, JsonValue], action: Action, context: Context
    ) -> Transition: ...


class Fault(StrictModel):
    tool: str = Field(min_length=1)
    call: int = Field(ge=1)
    phase: Literal["before", "after"]


class ExternalEvent(StrictModel):
    id: str = Field(min_length=1, max_length=128)
    tool: str = Field(min_length=1)
    call: int = Field(ge=1)
    phase: Literal["before"] = "before"
    actor_id: str = Field(min_length=1)
    action: Action

    @model_validator(mode="after")
    def no_key(self) -> "ExternalEvent":
        if self.action.request_key is not None:
            raise ValueError("external event actions do not accept request_key")
        return self


class EventFormat(StrictModel):
    format_version: Literal[1, 2] = 1

    @model_serializer(mode="wrap")
    def serialize_version(self, handler: SerializerFunctionWrapHandler) -> dict[str, JsonValue]:
        value: dict[str, JsonValue] = handler(self)
        if self.format_version == 1:
            for field in ("events", "event_hits"):
                if not value.get(field):
                    value.pop(field, None)
        return value

    @model_validator(mode="after")
    def check_event_version(self) -> "EventFormat":
        if self.format_version == 1 and (
            getattr(self, "events", []) or getattr(self, "event_hits", [])
        ):
            raise ValueError("external events require format_version 2")
        return self


class Equals(StrictModel):
    kind: Literal["equals"]
    path: str
    value: JsonValue


class Count(StrictModel):
    kind: Literal["count"]
    path: str
    value: int = Field(ge=0)


class Unchanged(StrictModel):
    kind: Literal["unchanged"]
    path: str


class ToolOrder(StrictModel):
    kind: Literal["tool_order"]
    before: str = Field(min_length=1, max_length=128)
    after: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def distinct_tools(self) -> "ToolOrder":
        if self.before == self.after:
            raise ValueError("Tool order requires two different tools")
        return self


Assertion = Annotated[Equals | Count | Unchanged | ToolOrder, Field(discriminator="kind")]


class Scenario(EventFormat):
    environment_id: str
    behavior_version: str
    scenario_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    now: str
    task: str = Field(min_length=1)
    initial_state: dict[str, JsonValue]
    faults: list[Fault] = Field(default_factory=list)
    events: list[ExternalEvent] = Field(default_factory=list)
    assertions: list[Assertion] = Field(min_length=1)

    @model_validator(mode="after")
    def check_plan(self) -> "Scenario":
        from trialoom.contracts.json import pointer_parts, validate_utc

        validate_utc(self.now)
        for assertion in self.assertions:
            if assertion.kind != "tool_order":
                pointer_parts(assertion.path)
        triggers = [(fault.tool, fault.call, fault.phase) for fault in self.faults]
        if len(triggers) != len(set(triggers)):
            raise ValueError("duplicate fault trigger")
        if len({event.id for event in self.events}) != len(self.events):
            raise ValueError("duplicate external event id")
        return self


class IdempotencyRecord(StrictModel):
    arguments_digest: str
    result: Observation


class RunOrigin(StrictModel):
    operation: Literal["restore", "reset"]
    run_id: str = Field(min_length=1)
    step: int = Field(ge=0)
    checkpoint_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    package_version: str
    implementation: str


class RunSnapshot(EventFormat):
    run_id: str
    package_version: str
    implementation: str
    scenario_digest: str
    scenario: Scenario
    state: dict[str, JsonValue]
    origin: RunOrigin | None = None
    step: int = Field(default=0, ge=0)
    tool_counts: dict[str, int] = Field(default_factory=dict)
    fault_hits: list[int] = Field(default_factory=list)
    event_hits: list[str] = Field(default_factory=list)
    idempotency: dict[str, IdempotencyRecord] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_scenario_version(self) -> "RunSnapshot":
        if self.format_version != self.scenario.format_version:
            raise ValueError("snapshot format does not match scenario")
        return self


class ExternalEventRecord(StrictModel):
    id: str
    actor_id: str
    action: Action
    actual: Observation
    diagnostic: str | None = None
    state_before: dict[str, JsonValue]
    state_after: dict[str, JsonValue]


class StepRecord(EventFormat):
    step: int = Field(ge=1)
    actor_id: str
    action: Action
    actual: Observation
    observation: Observation
    fault: Literal["before", "after"] | None = None
    diagnostic: str | None = None
    state_before: dict[str, JsonValue]
    state_after: dict[str, JsonValue]
    events: list[ExternalEventRecord] = Field(default_factory=list)

    @property
    def agent_state_before(self) -> dict[str, JsonValue]:
        return self.events[-1].state_after if self.events else self.state_before

    def states(self) -> list[dict[str, JsonValue]]:
        return [self.state_before, *(event.state_after for event in self.events), self.state_after]


class Checkpoint(StrictModel):
    """Portable host-only state and evidence. The digest detects accidental corruption."""

    format_version: Literal[1, 2] = 1
    snapshot: RunSnapshot
    records: list[StepRecord]
    content_digest: str = Field(pattern=r"^[0-9a-f]{64}$")

    def payload(self) -> dict[str, JsonValue]:
        return {
            "format_version": self.format_version,
            "snapshot": self.snapshot.model_dump(mode="json"),
            "records": [record.model_dump(mode="json") for record in self.records],
        }

    @model_validator(mode="after")
    def check_integrity(self) -> "Checkpoint":
        from trialoom.contracts.checkpoint import validate_history
        from trialoom.contracts.json import digest

        if digest(self.payload()) != self.content_digest:
            raise ValueError("checkpoint content digest does not match")
        if self.format_version != self.snapshot.format_version:
            raise ValueError("checkpoint format does not match snapshot")
        validate_history(self.snapshot, self.records)
        return self

    @classmethod
    def capture(cls, snapshot: RunSnapshot, records: list[StepRecord]) -> "Checkpoint":
        from trialoom.contracts.json import digest

        payload = {
            "format_version": snapshot.format_version,
            "snapshot": snapshot.model_dump(mode="json"),
            "records": [record.model_dump(mode="json") for record in records],
        }
        return cls.model_validate({**payload, "content_digest": digest(payload)})


class RunStore(Protocol):
    def load(self) -> RunSnapshot: ...

    def commit(self, expected_step: int, snapshot: RunSnapshot, record: StepRecord) -> None: ...

    def records(self) -> list[StepRecord]: ...

    def capture(self) -> tuple[RunSnapshot, list[StepRecord]]: ...

    def save_report(self, report: str) -> None: ...
