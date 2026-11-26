from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, model_validator

from trialoom.contracts.json import validate_utc
from trialoom.contracts.models import StrictModel

Identifier = Annotated[str, Field(min_length=1, max_length=128)]
Utc = Annotated[str, AfterValidator(validate_utc)]
Version = Annotated[int, Field(ge=1, le=9007199254740991)]


class Calendar(StrictModel):
    name: str = Field(min_length=1)
    permissions: dict[Identifier, Literal["reader", "writer", "freebusy"]]


class Event(StrictModel):
    calendar_id: Identifier
    title: str = Field(min_length=1, max_length=500)
    start: Utc
    end: Utc
    attendees: list[Identifier] = Field(default_factory=list)
    version: Version = 1

    @model_validator(mode="after")
    def check_interval(self) -> Self:
        if self.start >= self.end:
            raise ValueError("start must precede end")
        if len(self.attendees) != len(set(self.attendees)):
            raise ValueError("duplicate attendee")
        return self


class CalendarState(StrictModel):
    format_version: Literal[1] = 1
    users: list[Identifier]
    calendars: dict[Identifier, Calendar]
    events: dict[Identifier, Event]
    next_event_id: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def check_references(self) -> Self:
        if len(self.users) != len(set(self.users)):
            raise ValueError("duplicate user")
        for calendar in self.calendars.values():
            if not set(calendar.permissions) <= set(self.users):
                raise ValueError("unknown permission subject")
        for event in self.events.values():
            if event.calendar_id not in self.calendars:
                raise ValueError("unknown event calendar")
            if not set(event.attendees) <= set(self.users):
                raise ValueError("unknown attendee")
        return self


class ListCalendars(StrictModel):
    pass


class CalendarRef(StrictModel):
    calendar_id: Identifier


class EventRef(CalendarRef):
    event_id: Identifier


class TimeRange(CalendarRef):
    start: Utc
    end: Utc

    @model_validator(mode="after")
    def check_interval(self) -> Self:
        if self.start >= self.end:
            raise ValueError("start must precede end")
        return self


class CreateEvent(CalendarRef):
    title: str = Field(min_length=1, max_length=500)
    start: Utc
    end: Utc
    attendees: list[Identifier] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_event(self) -> Self:
        Event.model_validate(self.model_dump())
        return self


class UpdateEvent(EventRef):
    if_version: Version
    title: str | None = Field(default=None, min_length=1, max_length=500)
    start: Utc | None = None
    end: Utc | None = None
    attendees: list[Identifier] | None = None

    @model_validator(mode="after")
    def check_patch(self) -> Self:
        fields = self.model_fields_set - {"calendar_id", "event_id", "if_version"}
        if not fields or any(getattr(self, field) is None for field in fields):
            raise ValueError("provide at least one non-null update field")
        return self


class DeleteEvent(EventRef):
    if_version: Version


TOOL_MODELS: dict[str, type[StrictModel]] = {
    "list_calendars": ListCalendars,
    "list_events": TimeRange,
    "get_event": EventRef,
    "get_availability": TimeRange,
    "create_event": CreateEvent,
    "update_event": UpdateEvent,
    "delete_event": DeleteEvent,
}
