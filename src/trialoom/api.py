"""Host composition: choose a concrete store, environment, and verifier here."""

import asyncio
import functools
from copy import deepcopy
from pathlib import Path
from typing import Self
from uuid import uuid4

from trialoom import __version__
from trialoom.contracts import Environment, RunSnapshot, Scenario
from trialoom.contracts.checkpoint import validate_history
from trialoom.contracts.json import digest
from trialoom.contracts.models import Checkpoint, IdempotencyRecord, RunOrigin, StepRecord
from trialoom.environments.builtin import builtin_environment
from trialoom.runtime import RunSession
from trialoom.snapshots import write_checkpoint
from trialoom.storage.sqlite import SQLiteStore
from trialoom.verification import RunReport, verify


class Run(RunSession):
    @classmethod
    async def create(
        cls,
        path: str | Path,
        scenario: Scenario,
        environment: Environment,
        *,
        implementation: str = "development-unidentified",
    ) -> Self:
        scenario = Scenario.model_validate(scenario.model_dump(mode="json"))
        cls._check_environment(scenario, environment)
        scenario.initial_state = environment.validate_state(scenario.initial_state)
        environment.validate_actor(scenario.initial_state, scenario.actor_id)
        snapshot = RunSnapshot(
            format_version=scenario.format_version,
            run_id=str(uuid4()),
            package_version=__version__,
            implementation=implementation,
            scenario_digest=digest(scenario.model_dump(mode="json")),
            scenario=scenario,
            state=scenario.initial_state,
        )
        store = SQLiteStore(Path(path))
        session = cls(store, environment)
        try:
            await session._submit(functools.partial(store.initialize, snapshot))
        except BaseException:
            await session.aclose()
            raise
        return session

    @classmethod
    async def open(cls, path: str | Path, environment: Environment | None = None) -> Self:
        """Open a saved run, resolving its built-in engine unless one is supplied."""
        store = SQLiteStore(Path(path))
        snapshot = await asyncio.to_thread(store.load)
        if digest(snapshot.scenario.model_dump(mode="json")) != snapshot.scenario_digest:
            raise ValueError("scenario content digest does not match")
        if environment is None:
            environment = builtin_environment(snapshot.scenario)
        cls._check_environment(snapshot.scenario, environment)
        environment.validate_state(snapshot.state)
        environment.validate_actor(snapshot.state, snapshot.scenario.actor_id)
        return cls(store, environment)

    @staticmethod
    def _check_environment(scenario: Scenario, environment: Environment) -> None:
        if (scenario.environment_id, scenario.behavior_version) != (
            environment.environment_id,
            environment.behavior_version,
        ):
            raise ValueError("environment identity or behavior version does not match")
        if any(fault.tool not in environment.tool_names for fault in scenario.faults):
            raise ValueError("fault references an unsupported tool")
        for assertion in scenario.assertions:
            if assertion.kind == "tool_order" and (
                assertion.before not in environment.tool_names
                or assertion.after not in environment.tool_names
            ):
                raise ValueError("tool order references an unsupported tool")
        for event in scenario.events:
            if (
                event.tool not in environment.tool_names
                or event.action.tool not in environment.tool_names
            ):
                raise ValueError("event references an unsupported tool")
            environment.validate_actor(scenario.initial_state, event.actor_id)

    async def report(self) -> RunReport:
        def build() -> RunReport:
            snapshot, records = self._store.capture()
            report = verify(snapshot, records)
            self._store.save_report(report.model_dump_json())
            return report

        return await self._submit(build)

    async def checkpoint(self) -> Checkpoint:
        def capture() -> Checkpoint:
            snapshot, records = self._store.capture()
            self._validate_checkpoint_state(snapshot, records, self._environment)
            return Checkpoint.capture(snapshot, records)

        return await self._submit(capture)

    async def save_checkpoint(self, path: str | Path) -> Checkpoint:
        def save() -> Checkpoint:
            snapshot, records = self._store.capture()
            self._validate_checkpoint_state(snapshot, records, self._environment)
            checkpoint = Checkpoint.capture(snapshot, records)
            write_checkpoint(path, checkpoint)
            return checkpoint

        return await self._submit(save)

    @classmethod
    async def restore(
        cls,
        path: str | Path,
        checkpoint: Checkpoint,
        environment: Environment,
        *,
        implementation: str = "development-unidentified",
    ) -> Self:
        checkpoint = Checkpoint.model_validate(checkpoint.model_dump(mode="json"))
        snapshot = checkpoint.snapshot
        cls._check_environment(snapshot.scenario, environment)
        cls._validate_checkpoint_state(snapshot, checkpoint.records, environment)
        restored = snapshot.model_copy(deep=True)
        restored.run_id = str(uuid4())
        restored.package_version = __version__
        restored.implementation = implementation
        restored.origin = cls._origin(checkpoint, "restore")
        store = SQLiteStore(Path(path))
        session = cls(store, environment)
        try:
            await session._submit(functools.partial(store.initialize, restored, checkpoint.records))
        except BaseException:
            await session.aclose()
            raise
        return session

    async def reset(
        self,
        path: str | Path,
        *,
        implementation: str = "development-unidentified",
    ) -> Self:
        checkpoint = await self.checkpoint()
        scenario = checkpoint.snapshot.scenario
        snapshot = RunSnapshot(
            format_version=scenario.format_version,
            run_id=str(uuid4()),
            package_version=__version__,
            implementation=implementation,
            scenario_digest=checkpoint.snapshot.scenario_digest,
            scenario=scenario.model_copy(deep=True),
            state=scenario.initial_state,
            origin=self._origin(checkpoint, "reset"),
        )
        store = SQLiteStore(Path(path))
        session = type(self)(store, self._environment)
        try:
            await session._submit(functools.partial(store.initialize, snapshot))
        except BaseException:
            await session.aclose()
            raise
        return session

    @staticmethod
    def _origin(checkpoint: Checkpoint, operation: str) -> RunOrigin:
        source = checkpoint.snapshot
        return RunOrigin.model_validate(
            {
                "operation": operation,
                "run_id": source.run_id,
                "step": source.step,
                "checkpoint_digest": checkpoint.content_digest,
                "package_version": source.package_version,
                "implementation": source.implementation,
            }
        )

    @staticmethod
    def _validate_checkpoint_state(
        snapshot: RunSnapshot,
        records: list[StepRecord],
        environment: Environment,
    ) -> None:
        from trialoom.contracts import Action, Context
        from trialoom.contracts.json import canonical_json

        validate_history(snapshot, records)
        environment.validate_state(snapshot.scenario.initial_state)
        environment.validate_state(snapshot.state)
        environment.validate_actor(snapshot.state, snapshot.scenario.actor_id)
        expected_cache: dict[str, IdempotencyRecord] = {}
        for record in records:
            environment.validate_state(record.state_before)
            environment.validate_state(record.state_after)
            for event in record.events:
                environment.validate_state(event.state_before)
                environment.validate_state(event.state_after)
                environment.validate_actor(event.state_before, event.actor_id)
            if record.actual.code != "OK" or record.action.request_key is None:
                continue
            context = Context(
                actor_id=record.actor_id,
                now=snapshot.scenario.now,
                step=record.step,
            )
            prepared = environment.prepare(
                deepcopy(record.agent_state_before),
                record.action.model_copy(deep=True),
                context,
            )
            if not isinstance(prepared, Action):
                raise ValueError("successful keyed operation is no longer valid")
            scope = canonical_json([context.actor_id, prepared.tool, prepared.request_key])
            value = IdempotencyRecord(
                arguments_digest=digest(prepared.arguments),
                result=record.actual,
            )
            if scope in expected_cache and expected_cache[scope] != value:
                raise ValueError("inconsistent idempotency evidence")
            expected_cache[scope] = value
        if snapshot.idempotency != expected_cache:
            raise ValueError("idempotency cache does not match the operation evidence")
