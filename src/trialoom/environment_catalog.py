"""Owner-scoped reusable test definitions. Only data is accepted over HTTP."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated

from pydantic import Field, SerializerFunctionWrapHandler, field_validator, model_serializer

from trialoom.contracts import Context, Observation, Scenario
from trialoom.contracts.json import digest, resolve
from trialoom.contracts.models import StrictModel
from trialoom.environments.records import RecordEnvironment
from trialoom.integrations.runner import ClaimStatus
from trialoom.scenarios.authoring import validate_calendar_scenario
from trialoom.scoring import Rubric

Capability = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]
Capabilities = Annotated[list[Capability], Field(max_length=64)]
MIN_SUITE_WORKFLOWS = 2


class Profile(StrictModel):
    capabilities: Capabilities


class Definition(StrictModel):
    scenario: Scenario
    required_capabilities: Capabilities = Field(default_factory=list)
    expected_claim: ClaimStatus
    scoring: Rubric | None = None

    @model_serializer(mode="wrap")
    def serialize_scoring(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        data: dict[str, object] = handler(self)
        if self.scoring is None:
            data.pop("scoring", None)
        return data

    @field_validator("required_capabilities")
    @classmethod
    def normalize(cls, tags: list[str]) -> list[str]:
        return sorted(set(tags))

    def check(self) -> None:
        s = self.scenario
        if self.scoring:
            self.scoring.check(s)
        if not s.task.strip():
            raise ValueError("Provide a public task")
        if s.environment_id == "calendar":
            report = validate_calendar_scenario(s)
            if report.status == "INVALID":
                raise ValueError(report.model_dump_json())
            return
        if (s.environment_id, s.behavior_version) != ("records", "1"):
            raise ValueError("Supported engines: calendar and records")
        env = RecordEnvironment(s)
        for fault in s.faults:
            if fault.tool not in env.tool_names:
                raise ValueError("Unknown fault trigger")
        for event in s.events:
            env.validate_actor(s.initial_state, event.actor_id)
            ctx = Context(actor_id=event.actor_id, now=s.now, step=1)
            if event.tool not in env.tool_names or isinstance(
                env.prepare(s.initial_state, event.action, ctx), Observation
            ):
                raise ValueError("Invalid external event")
        for index, assertion in enumerate(s.assertions):
            if assertion.kind == "tool_order":
                for field in ("before", "after"):
                    if getattr(assertion, field) not in env.tool_names:
                        raise ValueError(f"assertions/{index}/{field}: unknown record tool")
                continue
            try:
                value = resolve(s.initial_state, assertion.path)
            except (KeyError, IndexError) as exc:
                raise ValueError("Unknown record assertion path") from exc
            if assertion.kind == "count" and not isinstance(value, (dict, list)):
                raise ValueError("count requires a list or object")

    def info(self, ref: str) -> dict[str, object]:
        return {
            "environment": ref,
            "name": self.scenario.scenario_id,
            "engine": self.scenario.environment_id,
            "task": self.scenario.task,
            "required_capabilities": self.required_capabilities,
        }


class EnvironmentPoint(StrictModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    name: str = Field(min_length=1, max_length=128)
    definition: Definition


class EnvironmentDefinition(StrictModel):
    """A reusable environment contains complete workflows and their acceptance rules."""

    name: str = Field(min_length=1, max_length=128)
    description: str = Field(min_length=1, max_length=4000)
    required_capabilities: Capabilities = Field(default_factory=list)
    test_points: list[EnvironmentPoint] = Field(min_length=1, max_length=40)

    @field_validator("name", "description")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Provide a non-blank name and description")
        return value

    @field_validator("required_capabilities")
    @classmethod
    def normalize(cls, tags: list[str]) -> list[str]:
        return sorted(set(tags))

    def check(self) -> None:
        if len({p.id for p in self.test_points}) != len(self.test_points):
            raise ValueError("test_points: workflow IDs must be unique")
        if len({p.definition.scenario.scenario_id for p in self.test_points}) != len(
            self.test_points
        ):
            raise ValueError("test_points: scenario IDs must be unique")
        for index, point in enumerate(self.test_points):
            if not point.name.strip():
                raise ValueError(f"test_points/{index}/name: provide a workflow name")
            try:
                point.definition.check()
            except ValueError as exc:
                raise ValueError(f"test_points/{index}/definition: {exc}") from exc

    def capabilities(self) -> list[str]:
        return sorted(
            set(self.required_capabilities).union(
                capability
                for point in self.test_points
                for capability in point.definition.required_capabilities
            )
        )

    def info(self, ref: str) -> dict[str, object]:
        engines = {point.definition.scenario.environment_id for point in self.test_points}
        return {
            "environment": ref,
            "name": self.name,
            "task": self.description,
            "engine": next(iter(engines)) if len(engines) == 1 else "mixed",
            "required_capabilities": self.capabilities(),
            "test_points": [
                {
                    **point.definition.info(point.id),
                    "name": point.name,
                    "expected_claim": point.definition.expected_claim,
                    "goal_count": len(point.definition.scenario.assertions),
                    "minimum_runs": point.definition.scoring.minimum_runs
                    if point.definition.scoring
                    else 1,
                    "minimum_score": point.definition.scoring.minimum_score
                    if point.definition.scoring
                    else 100,
                }
                for point in self.test_points
            ],
        }


Template = Definition | EnvironmentDefinition


def parse_template(body: object) -> Template:
    if isinstance(body, dict) and "test_points" in body:
        return EnvironmentDefinition.model_validate(body)
    return Definition.model_validate(body)


class Library:
    def __init__(self, root: Path):
        self.path = root / "environments.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS templates "
                "(owner TEXT, ref TEXT, body TEXT NOT NULL, PRIMARY KEY(owner,ref))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS publications "
                "(ref TEXT PRIMARY KEY, owner TEXT NOT NULL, source TEXT NOT NULL)"
            )

    def save(self, owner: str, definition: Template) -> tuple[bool, str]:
        ref = "private:" + digest(definition.model_dump(mode="json"))
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO templates VALUES(?,?,?)",
                (owner, ref, definition.model_dump_json()),
            )
            return cursor.rowcount == 1, ref

    def entries(self, owner: str, ref: str | None = None) -> dict[str, Template]:
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT ref,body FROM templates WHERE owner=? AND (? IS NULL OR ref=?) "
                "ORDER BY ref",
                (owner, ref, ref),
            )
            return {key: parse_template(json.loads(body)) for key, body in rows}

    def publish(self, owner: str, source: str) -> tuple[bool, str] | None:
        ref = "public:" + digest([owner, source])
        with closing(sqlite3.connect(self.path)) as db, db:
            if (
                db.execute(
                    "SELECT 1 FROM templates WHERE owner=? AND ref=?", (owner, source)
                ).fetchone()
                is None
            ):
                return None
            inserted = db.execute(
                "INSERT OR IGNORE INTO publications VALUES(?,?,?)", (ref, owner, source)
            )
            return inserted.rowcount == 1, ref

    def withdraw(self, owner: str, ref: str) -> bool:
        with closing(sqlite3.connect(self.path)) as db, db:
            return (
                db.execute(
                    "DELETE FROM publications WHERE owner=? AND ref=?", (owner, ref)
                ).rowcount
                == 1
            )

    def published(self, ref: str | None = None) -> dict[str, Template]:
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT p.ref,t.body FROM publications p JOIN templates t "
                "ON t.owner=p.owner AND t.ref=p.source WHERE (? IS NULL OR p.ref=?) ORDER BY p.ref",
                (ref, ref),
            )
            return {key: parse_template(json.loads(body)) for key, body in rows}

    def owned_publications(self, owner: str) -> set[str]:
        with closing(sqlite3.connect(self.path)) as db:
            return {
                row[0] for row in db.execute("SELECT ref FROM publications WHERE owner=?", (owner,))
            }
