from pydantic import JsonValue, ValidationError

from trialoom.contracts import Action, Context, Observation, Transition
from trialoom.environments.calendar.models import TOOL_MODELS, CalendarState, Event

WRITES = {"create_event", "update_event", "delete_event"}


class CalendarEnvironment:
    environment_id = "calendar"
    behavior_version = "0.1"
    tool_names = frozenset(TOOL_MODELS)

    def validate_state(self, state: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return CalendarState.model_validate(state).model_dump(mode="json")

    def validate_actor(self, state: dict[str, JsonValue], actor_id: str) -> None:
        if actor_id not in CalendarState.model_validate(state).users:
            raise ValueError("scenario actor is not a calendar user")

    def prepare(
        self, state: dict[str, JsonValue], action: Action, context: Context
    ) -> Action | Observation:
        model = TOOL_MODELS.get(action.tool)
        if model is None:
            return Observation(code="UNSUPPORTED_TOOL", message="Tool is not supported.")
        if action.request_key is not None and action.tool != "create_event":
            return Observation(
                code="INVALID_INPUT", message="Only create_event accepts request_key."
            )
        try:
            args = model.model_validate(action.arguments).model_dump(mode="json", exclude_none=True)
        except ValidationError:
            return Observation(
                code="INVALID_INPUT", message="Arguments do not match the tool schema."
            )
        world = CalendarState.model_validate(state)
        if context.actor_id not in world.users:
            return Observation(code="PERMISSION_DENIED", message="Actor is not a scenario user.")
        if action.tool != "list_calendars":
            calendar = world.calendars.get(args["calendar_id"])
            if calendar is None:
                return Observation(code="NOT_FOUND", message="Calendar does not exist.")
            role = calendar.permissions.get(context.actor_id)
            allowed = (
                role == "writer"
                if action.tool in WRITES
                else role is not None
                if action.tool == "get_availability"
                else role in {"reader", "writer"}
            )
            if not allowed:
                return Observation(code="PERMISSION_DENIED", message="Calendar permission denied.")
        return Action(tool=action.tool, arguments=args, request_key=action.request_key)

    def transition(
        self, state: dict[str, JsonValue], action: Action, context: Context
    ) -> Transition:
        # Both models and dictionaries are fresh copies. No proposal mutates the caller's snapshot.
        world = CalendarState.model_validate(state)
        args = action.arguments
        tool = action.tool

        def result(code: str = "OK", data: JsonValue = None, message: str = "") -> Transition:
            return Transition(
                state=world.model_dump(mode="json"),
                result=Observation.model_validate({"code": code, "data": data, "message": message}),
            )

        if tool == "list_calendars":
            return result(
                data=[
                    {"id": key, "name": cal.name, "role": cal.permissions[context.actor_id]}
                    for key, cal in sorted(world.calendars.items())
                    if context.actor_id in cal.permissions
                ]
            )
        calendar_id = str(args["calendar_id"])
        if tool in {"list_events", "get_availability"}:
            matches = [
                (key, event)
                for key, event in world.events.items()
                if event.calendar_id == calendar_id
                and event.start < str(args["end"])
                and event.end > str(args["start"])
            ]
            matches.sort(key=lambda item: (item[1].start, item[0]))
            if tool == "get_availability":
                # Only busy intervals are visible, clipped to the requested half-open interval.
                return result(
                    data=[
                        {
                            "start": max(event.start, str(args["start"])),
                            "end": min(event.end, str(args["end"])),
                        }
                        for _, event in matches
                    ]
                )
            return result(data=[{"id": key, **event.model_dump()} for key, event in matches])
        if tool == "create_event":
            try:
                event = Event.model_validate(args)
                if not set(event.attendees) <= set(world.users):
                    return result("INVALID_INPUT", message="Unknown attendee.")
            except ValidationError:
                return result("INVALID_INPUT", message="Invalid event.")
            while f"event-{world.next_event_id:06d}" in world.events:
                world.next_event_id += 1
            event_id = f"event-{world.next_event_id:06d}"
            world.next_event_id += 1
            world.events[event_id] = event
            return result(data={"id": event_id, **event.model_dump()})
        event_id = str(args["event_id"])
        existing = world.events.get(event_id)
        if existing is None or existing.calendar_id != calendar_id:
            return result("NOT_FOUND", message="Event does not exist in this calendar.")
        if tool == "get_event":
            return result(data={"id": event_id, **existing.model_dump()})
        if existing.version != args["if_version"]:
            return result("CONFLICT", message="Resource version does not match.")
        if tool == "delete_event":
            del world.events[event_id]
            return result(data={"id": event_id, "deleted": True})
        if tool == "update_event":
            updated = existing.model_dump()
            updated.update(
                {
                    k: v
                    for k, v in args.items()
                    if k
                    not in {
                        "calendar_id",
                        "event_id",
                        "if_version",
                    }
                }
            )
            updated["version"] = existing.version + 1
            try:
                event = Event.model_validate(updated)
                if not set(event.attendees) <= set(world.users):
                    return result("INVALID_INPUT", message="Unknown attendee.")
            except ValidationError:
                return result("INVALID_INPUT", message="Invalid event update.")
            world.events[event_id] = event
            return result(data={"id": event_id, **event.model_dump()})
        raise ValueError("transition requires a prepared action")

    def tool_schemas(self) -> dict[str, JsonValue]:
        return {name: model.model_json_schema() for name, model in TOOL_MODELS.items()}
