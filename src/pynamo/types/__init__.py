"""Field types and small sub-models shared by models across an application.

Every type here is safe to write to DynamoDB as it's dumped, so a model built from them
can be `put` without converting its attributes:

- `Datetime` and `DatetimeNow` are stored as UTC ISO 8601 strings. Plain datetimes are
  stored as ISO text too, but keep their offset, so they don't sort in time order.
- `UUID4`, `UUID4Default` and `Id` are identifiers stored as text, safe to use in key
  templates. Only `UUID4Default` generates a value when it's left out.
- `Email` and `Telephone` are strings checked for their basic shape.
- `UKAddress` is a UK postal address, stored as a map.
"""

import datetime
import uuid
from typing import Annotated

import pydantic


def _to_utc(value: datetime.datetime) -> datetime.datetime:
    """Convert a timezone-aware datetime to UTC.

    Raises:
        ValueError: If the datetime is naive, as its moment in time is unknown
    """
    if value.tzinfo is not None and value.utcoffset() is not None:
        return value.astimezone(datetime.UTC)
    raise ValueError("datetime must be timezone-aware")


# A timezone-aware datetime, normalised to UTC and stored as an ISO 8601 string
type Datetime = Annotated[
    datetime.datetime,
    pydantic.AfterValidator(_to_utc),
    pydantic.PlainSerializer(lambda value: value.isoformat(), return_type=str),
]

# A Datetime defaulting to construction time; a plain alias, as `type` drops defaults
DatetimeNow = Annotated[
    Datetime,
    pydantic.Field(default_factory=lambda: datetime.datetime.now(datetime.UTC)),
]


def _check_uuid4(value: str) -> str:
    """Check that a value is a version 4 UUID, returning it in canonical form.

    The canonical form is lowercase and hyphenated, so one ID always gives one key.

    Raises:
        ValueError: If the value isn't a UUID, or is a UUID of another version
    """
    parsed = uuid.UUID(value)
    if parsed.version == 4:
        return str(parsed)
    raise ValueError(f"UUID must be version 4, not version {parsed.version}")


# A version 4 UUID stored as text, with no default
type UUID4 = Annotated[str, pydantic.AfterValidator(_check_uuid4)]

# A UUID4 defaulting to a new random UUID; a plain alias, as `type` drops defaults
UUID4Default = Annotated[
    UUID4,
    pydantic.Field(default_factory=lambda: str(uuid.uuid4())),
]

# An identifier from elsewhere, without whitespace or `#`, the key template separator
type Id = Annotated[str, pydantic.Field(min_length=1, pattern=r"^[^\s#]+$")]

# An email address, checked only for its basic shape to avoid extra dependencies
type Email = Annotated[str, pydantic.Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]

# A telephone number: digits, spaces, brackets and dashes, with an optional leading +
type Telephone = Annotated[str, pydantic.Field(pattern=r"^\+?[0-9 ()\-]{6,20}$")]


class UKAddress(pydantic.BaseModel):
    """A UK postal address.

    Attributes:
        line_1: The first line, usually the building and street
        line_2: An optional second line, such as a flat or locality
        town: The post town
        county: The county, which Royal Mail no longer requires
        postcode: The postcode, which isn't checked against the postcode format
    """

    line_1: str
    line_2: str | None = None
    town: str
    county: str | None = None
    postcode: str


__all__ = [
    "UUID4",
    "Datetime",
    "DatetimeNow",
    "Email",
    "Id",
    "Telephone",
    "UKAddress",
    "UUID4Default",
]
