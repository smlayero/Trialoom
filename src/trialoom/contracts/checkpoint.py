from trialoom.contracts.json import canonical_json, digest
from trialoom.contracts.models import RunSnapshot, StepRecord


def validate_history(snapshot: RunSnapshot, records: list[StepRecord]) -> None:
    """Check structural continuity without rerunning domain operations."""
    if digest(snapshot.scenario.model_dump(mode="json")) != snapshot.scenario_digest:
        raise ValueError("scenario content digest does not match")
    if len(records) != snapshot.step:
        raise ValueError("step evidence is incomplete")
    previous = snapshot.scenario.initial_state
    counts: dict[str, int] = {}
    fault_hits: list[int] = []
    event_hits: list[str] = []
    for index, record in enumerate(records, 1):
        if record.step != index or record.actor_id != snapshot.scenario.actor_id:
            raise ValueError("step identity or actor does not match")
        if canonical_json(record.state_before) != canonical_json(previous):
            raise ValueError("step evidence has a discontinuous state chain")
        counts[record.action.tool] = counts.get(record.action.tool, 0) + 1
        if record.format_version != snapshot.format_version:
            raise ValueError("step format does not match snapshot")
        planned = [
            event
            for event in snapshot.scenario.events
            if event.tool == record.action.tool and event.call == counts[record.action.tool]
        ]
        if [event.id for event in planned] != [event.id for event in record.events]:
            raise ValueError("external event schedule does not match evidence")
        event_state = record.state_before
        for definition, event in zip(planned, record.events, strict=True):
            if definition.actor_id != event.actor_id or definition.action != event.action:
                raise ValueError("external event identity or action does not match plan")
            if canonical_json(event.state_before) != canonical_json(event_state):
                raise ValueError("external event state chain is discontinuous")
            if event.actual.code != "OK" and canonical_json(event.state_before) != canonical_json(
                event.state_after
            ):
                raise ValueError("a rejected external event changed state")
            event_state = event.state_after
            event_hits.append(event.id)
        if any(event.actual.code != "OK" for event in record.events) and (
            record.actual.code != "ERROR" or record.fault is not None
        ):
            raise ValueError("failed external event did not block the agent operation")
        if record.fault is not None:
            matches = [
                i
                for i, fault in enumerate(snapshot.scenario.faults)
                if (fault.tool, fault.call, fault.phase)
                == (
                    record.action.tool,
                    counts[record.action.tool],
                    record.fault,
                )
            ]
            if len(matches) != 1:
                raise ValueError("step fault does not match the scenario plan")
            fault_hits.extend(matches)
            if record.fault == "before":
                if record.actual.code != "TEMPORARY_FAILURE" or record.actual != record.observation:
                    raise ValueError("invalid before-fault evidence")
            elif record.actual.code != "OK" or record.observation.code != "UNKNOWN":
                raise ValueError("invalid after-fault evidence")
            elif record.observation.data is not None:
                raise ValueError("after-fault observation exposes execution data")
        elif record.actual != record.observation:
            raise ValueError("observation differs without a recorded fault")
        if record.actual.code != "OK" and canonical_json(
            record.agent_state_before
        ) != canonical_json(record.state_after):
            raise ValueError("a rejected domain operation changed state")
        previous = record.state_after
    if canonical_json(previous) != canonical_json(snapshot.state):
        raise ValueError("current state does not match the step evidence")
    if counts != snapshot.tool_counts or fault_hits != snapshot.fault_hits:
        raise ValueError("runtime counters do not match the step evidence")
    if event_hits != snapshot.event_hits:
        raise ValueError("external event progress does not match evidence")
