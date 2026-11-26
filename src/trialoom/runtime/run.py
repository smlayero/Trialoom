import asyncio
import functools
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from typing import Literal, Self, TypeVar

from pydantic import JsonValue

from trialoom.contracts import (
    Action,
    Context,
    Environment,
    Observation,
    RunSnapshot,
    StepRecord,
)
from trialoom.contracts.json import canonical_json, digest
from trialoom.contracts.models import (
    ExternalEvent,
    ExternalEventRecord,
    IdempotencyRecord,
    RunStore,
)

T = TypeVar("T")


class RunSession:
    """A host session. Give an agent only `call`, never the host's snapshot/report API.

    Submitted calls run serially on one worker. Cancellation of a waiting coroutine does
    not revoke an accepted operation; its committed evidence remains available to the host.
    """

    def __init__(self, store: RunStore, environment: Environment) -> None:
        self._store = store
        self._environment = environment
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trialoom")
        self._closed = False

    async def _submit(self, operation: Callable[[], T]) -> T:
        if self._closed:
            raise RuntimeError("session is closed")
        future = self._worker.submit(operation)
        # Shield prevents asyncio cancellation from canceling queued concurrent futures.
        return await asyncio.shield(asyncio.wrap_future(future))

    async def call(
        self,
        tool: str,
        arguments: dict[str, JsonValue] | None = None,
        *,
        request_key: str | None = None,
    ) -> Observation:
        # Envelope errors raise ValidationError before acceptance; tool argument errors are results.
        action = Action(
            tool=tool, arguments={} if arguments is None else arguments, request_key=request_key
        )
        return await self.execute(action)

    async def execute(self, action: Action) -> Observation:
        action = Action.model_validate(action.model_dump(mode="json"))
        return await self._submit(functools.partial(self._execute, action))

    def _external_event(
        self, event: ExternalEvent, state: dict[str, JsonValue], snapshot: RunSnapshot
    ) -> ExternalEventRecord:
        before = deepcopy(state)
        after = deepcopy(state)
        diagnostic = None
        context = Context(actor_id=event.actor_id, now=snapshot.scenario.now, step=snapshot.step)
        try:
            prepared = self._environment.prepare(
                deepcopy(before), event.action.model_copy(deep=True), context
            )
            if isinstance(prepared, Observation):
                actual = prepared
            else:
                transition = self._environment.transition(deepcopy(before), prepared, context)
                after = self._environment.validate_state(transition.state)
                actual = transition.result
                if actual.code != "OK" and canonical_json(before) != canonical_json(after):
                    raise ValueError("a rejected external event changed state")
        except Exception as exc:
            after = before
            actual = Observation(code="ERROR", message="External event execution failed.")
            diagnostic = f"{type(exc).__name__}: {exc}"
        return ExternalEventRecord(
            id=event.id,
            actor_id=event.actor_id,
            action=event.action,
            actual=actual,
            diagnostic=diagnostic,
            state_before=before,
            state_after=after,
        )

    def _execute(self, action: Action) -> Observation:
        current = self._store.load()
        snapshot = current.model_copy(deep=True)
        snapshot.step += 1
        count = snapshot.tool_counts.get(action.tool, 0) + 1
        snapshot.tool_counts[action.tool] = count
        context = Context(
            actor_id=snapshot.scenario.actor_id,
            now=snapshot.scenario.now,
            step=snapshot.step,
        )
        state = deepcopy(current.state)
        events = []
        for event in snapshot.scenario.events:
            if (
                event.tool == action.tool
                and event.call == count
                and event.id not in snapshot.event_hits
            ):
                executed = self._external_event(event, state, snapshot)
                events.append(executed)
                snapshot.event_hits.append(event.id)
                state = deepcopy(executed.state_after)
        agent_before = deepcopy(state)
        snapshot.state = deepcopy(state)
        diagnostic: str | None = None
        fault_phase: Literal["before", "after"] | None = None

        def hit(phase: str) -> bool:
            for index, fault in enumerate(snapshot.scenario.faults):
                if (fault.tool, fault.call, fault.phase) == (action.tool, count, phase):
                    snapshot.fault_hits.append(index)
                    return True
            return False

        try:
            if any(event.actual.code != "OK" for event in events):
                raise RuntimeError("external event failed; agent operation was not executed")
            prepared = self._environment.prepare(deepcopy(state), action, context)
            if isinstance(prepared, Observation):
                actual = prepared
            elif hit("before"):
                actual = Observation(
                    code="TEMPORARY_FAILURE", message="Operation was not executed."
                )
                fault_phase = "before"
            else:
                scope = canonical_json([context.actor_id, prepared.tool, prepared.request_key])
                args_digest = digest(prepared.arguments)
                cached = (
                    snapshot.idempotency.get(scope) if prepared.request_key is not None else None
                )
                if cached is not None:
                    actual = (
                        cached.result.model_copy(deep=True)
                        if cached.arguments_digest == args_digest
                        else Observation(
                            code="CONFLICT", message="Request key has different arguments."
                        )
                    )
                else:
                    transition = self._environment.transition(state, prepared, context)
                    # Invalid environment proposals become recorded errors, never partial commits.
                    new_state = self._environment.validate_state(transition.state)
                    if transition.result.code != "OK" and canonical_json(
                        new_state
                    ) != canonical_json(agent_before):
                        raise ValueError("a rejected domain operation changed state")
                    snapshot.state = new_state
                    actual = transition.result
                    if prepared.request_key is not None and actual.code == "OK":
                        snapshot.idempotency[scope] = IdempotencyRecord(
                            arguments_digest=args_digest,
                            result=actual.model_copy(deep=True),
                        )
            observation = actual.model_copy(deep=True)
            if actual.code == "OK" and hit("after"):
                fault_phase = "after"
                observation = Observation(code="UNKNOWN", message="Operation outcome is unknown.")
        except Exception as exc:
            snapshot.state = agent_before
            snapshot.idempotency = current.idempotency
            diagnostic = f"{type(exc).__name__}: {exc}"
            actual = Observation(code="ERROR", message="Environment execution failed.")
            observation = actual.model_copy(deep=True)
        record = StepRecord(
            format_version=snapshot.format_version,
            events=events,
            step=snapshot.step,
            actor_id=context.actor_id,
            action=action,
            actual=actual,
            observation=observation,
            fault=fault_phase,
            diagnostic=diagnostic,
            state_before=current.state,
            state_after=snapshot.state,
        )
        # No successful/unknown observation is returned unless the entire transaction committed.
        self._store.commit(current.step, snapshot, record)
        return observation

    async def snapshot(self) -> RunSnapshot:
        return await self._submit(self._store.load)

    async def records(self) -> list[StepRecord]:
        return await self._submit(self._store.records)

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            # Drain accepted calls without blocking the event loop or discarding their evidence.
            await asyncio.to_thread(self._worker.shutdown, wait=True)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
