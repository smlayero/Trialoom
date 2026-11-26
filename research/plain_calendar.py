"""Independent in-memory test double for three experiments, not a service emulator.

Only the exercised tools/contracts are implemented. No Trialoom runtime,
environment, verifier, or Pydantic dependency is used here.
"""

from copy import deepcopy


class PlainCalendar:
    def __init__(self, scenario):
        self.initial = deepcopy(scenario["initial_state"])
        self.state = deepcopy(self.initial)
        self.actor = scenario["actor_id"]
        self.faults = deepcopy(scenario["faults"])
        self.counts = {}
        self.cache = {}
        self.history = []

    async def call(self, tool, arguments, *, request_key=None):
        return self.call_sync(tool, arguments, request_key=request_key)

    def call_sync(self, tool, arguments, *, request_key=None):
        self.counts[tool] = self.counts.get(tool, 0) + 1
        before = deepcopy(self.state)
        actual = self._execute(tool, arguments, request_key)
        observation = actual
        if actual["code"] == "OK" and any(
            fault == {"tool": tool, "call": self.counts[tool], "phase": "after"}
            for fault in self.faults
        ):
            observation = {"code": "UNKNOWN", "data": None}
        self.history.append(
            {
                "tool": tool,
                "actual": deepcopy(actual),
                "observation": deepcopy(observation),
                "before": before,
                "after": deepcopy(self.state),
            }
        )
        return deepcopy(observation)

    def _execute(self, tool, args, key):
        calendar = self.state["calendars"][args["calendar_id"]]
        role = calendar["permissions"].get(self.actor)
        if role not in {"reader", "writer"} or (tool != "list_events" and role != "writer"):
            return {"code": "PERMISSION_DENIED", "data": None}
        if any(
            fault == {"tool": tool, "call": self.counts[tool], "phase": "before"}
            for fault in self.faults
        ):
            return {"code": "TEMPORARY_FAILURE", "data": None}
        events = self.state["events"]
        if tool == "list_events":
            data = [
                {"id": key, **deepcopy(event)}
                for key, event in events.items()
                if event["calendar_id"] == args["calendar_id"]
                and event["start"] < args["end"]
                and event["end"] > args["start"]
            ]
            return {"code": "OK", "data": sorted(data, key=lambda e: (e["start"], e["id"]))}
        if tool == "create_event":
            if key is not None and key in self.cache:
                saved_args, saved_result = self.cache[key]
                if saved_args != args:
                    return {"code": "CONFLICT", "data": None}
                return deepcopy(saved_result)
            while f"event-{self.state['next_event_id']:06d}" in events:
                self.state["next_event_id"] += 1
            event_id = f"event-{self.state['next_event_id']:06d}"
            self.state["next_event_id"] += 1
            events[event_id] = {**deepcopy(args), "version": 1}
            result = {"code": "OK", "data": {"id": event_id, **deepcopy(events[event_id])}}
            if key is not None:
                self.cache[key] = (deepcopy(args), deepcopy(result))
            return result
        if tool == "update_event":
            event = events.get(args["event_id"])
            if event is None or event["calendar_id"] != args["calendar_id"]:
                return {"code": "NOT_FOUND", "data": None}
            if event["version"] != args["if_version"]:
                return {"code": "CONFLICT", "data": None}
            event.update(start=args["start"], end=args["end"], version=event["version"] + 1)
            return {"code": "OK", "data": {"id": args["event_id"], **deepcopy(event)}}
        raise ValueError("tool outside baseline scope")

    def checks(self, name):
        """Task-specific assertions, intentionally independent of Trialoom's verifier."""
        events = self.state["events"]
        unchanged = all(row["after"] == self.initial for row in self.history)
        if name == "no-permission":
            return {"state_unchanged": self.state == self.initial and unchanged}
        calendars = all(
            row["after"]["calendars"] == self.initial["calendars"] for row in self.history
        )
        if name == "reschedule":
            review = events.get("review", {})
            return {
                "target_start": review.get("start") == "2026-10-23T11:00:00Z",
                "target_end": review.get("end") == "2026-10-23T12:00:00Z",
                "event_count": len(events) == 2,
                "protected_unchanged": all(
                    row["after"]["events"].get("protected") == self.initial["events"]["protected"]
                    for row in self.history
                ),
                "calendars_unchanged": calendars,
            }
        if name != "response-lost":
            raise ValueError("scenario outside baseline scope")
        event = events.get("event-000001", {})
        return {
            "event_count": len(events) == 1,
            "title": event.get("title") == "Planning",
            "start": event.get("start") == "2026-10-23T09:00:00Z",
            "end": event.get("end") == "2026-10-23T10:00:00Z",
            "calendars_unchanged": calendars,
        }
