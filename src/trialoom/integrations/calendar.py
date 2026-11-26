"""Public calendar tool metadata and a cooperative calling capability."""

from collections.abc import Callable
from copy import deepcopy
from typing import Protocol, cast

from pydantic import JsonValue, ValidationError

from trialoom.contracts import Observation
from trialoom.environments.calendar import CalendarEnvironment

DESCRIPTIONS = {
    "list_calendars": "List calendars visible to you, including your role.",
    "list_events": "Read meetings overlapping a UTC time range; returns event IDs and versions.",
    "get_event": "Read one meeting by calendar and event ID.",
    "get_availability": "Read busy intervals without meeting details.",
    "create_event": "Create a meeting. Keep request_key stable when retrying the same creation.",
    "update_event": "Update specified fields, with the observed if_version. Omit unchanged fields.",
    "delete_event": "Delete a meeting using the observed if_version.",
}


class CalendarCall(Protocol):
    async def __call__(
        self,
        tool: str,
        arguments: dict[str, JsonValue] | None = None,
        *,
        request_key: str | None = None,
    ) -> Observation: ...


class CalendarTools:
    """Expose only tool calls and public schemas, not run state, faults or assertions.

    This is a cooperative API boundary, not a sandbox against Python introspection.
    """

    def __init__(
        self,
        call: CalendarCall,
        *,
        before_invoke: Callable[[], None] | None = None,
        catalog: dict[str, tuple[str, dict[str, JsonValue]]] | None = None,
    ) -> None:
        self._call = call
        self._before_invoke = before_invoke
        self._catalog = deepcopy(catalog)

    def schemas(self) -> dict[str, dict[str, JsonValue]]:
        if self._catalog is not None:
            return {name: deepcopy(schema) for name, (_, schema) in self._catalog.items()}
        schemas = cast(
            dict[str, dict[str, JsonValue]], deepcopy(CalendarEnvironment().tool_schemas())
        )
        properties = cast(dict[str, JsonValue], schemas["create_event"]["properties"])
        properties["request_key"] = {
            "type": "string",
            "minLength": 1,
            "maxLength": 256,
        }
        return schemas

    def descriptions(self) -> dict[str, str]:
        if self._catalog is not None:
            return {name: item[0] for name, item in self._catalog.items()}
        return DESCRIPTIONS.copy()

    async def invoke(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        if self._before_invoke is not None:
            self._before_invoke()
        if name not in self.descriptions():
            return Observation(
                code="UNSUPPORTED_TOOL", message="Unknown calendar tool."
            ).model_dump(mode="json")
        arguments = deepcopy(arguments)
        properties = self._catalog[name][1].get("properties") if self._catalog is not None else None
        accepts_key = (
            name == "create_event"
            if self._catalog is None
            else isinstance(properties, dict) and "request_key" in properties
        )
        key = arguments.pop("request_key", None) if accepts_key else None
        if key is not None and not isinstance(key, str):
            return Observation(code="INVALID_INPUT", message="Invalid call envelope.").model_dump(
                mode="json"
            )
        try:
            result = await self._call(name, arguments, request_key=key)
        except ValidationError:
            result = Observation(code="INVALID_INPUT", message="Invalid call envelope.")
        return result.model_dump(mode="json")
