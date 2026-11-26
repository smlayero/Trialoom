"""PydanticAI tools, loaded only when requested; install the agent extra."""

from importlib import import_module
from typing import Any

from pydantic import JsonValue

from trialoom.integrations.calendar import CalendarCall, CalendarTools


def make_calendar_tools(call: CalendarCall | CalendarTools) -> list[Any]:
    try:
        tool_class = import_module("pydantic_ai").Tool
    except ModuleNotFoundError as exc:
        raise RuntimeError("PydanticAI integration requires trialoom[agent].") from exc
    public = call if isinstance(call, CalendarTools) else CalendarTools(call)

    def bind(name: str) -> Any:
        async def invoke(**arguments: JsonValue) -> dict[str, JsonValue]:
            return await public.invoke(name, arguments)

        return invoke

    return [
        tool_class.from_schema(
            bind(name), name, public.descriptions()[name], schema, sequential=True
        )
        for name, schema in public.schemas().items()
    ]
