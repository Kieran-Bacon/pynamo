"""Field types and small sub-models shared by models across an application.

Every type here is safe to write to DynamoDB as it's dumped, so a model built from them
can be `put` without converting its attributes:

- `Datetime` and `DatetimeNow` are stored as UTC ISO 8601 strings. Plain datetimes are
  stored as ISO text too, but keep their offset, so they don't sort in time order.
- `UUID` (any version), `UUID1` to `UUID8` (one version each, except 2) and `Id` are
  identifiers stored as text, safe to use in key templates. Only the `...Default`
  variants generate a value when it's left out; `UUIDDefault` generates version 4.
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


def _uuid_validator(version: int | None) -> pydantic.AfterValidator:
    """Build a validator that checks a UUID's version and returns its canonical form.

    The canonical form is lowercase and hyphenated, so one ID always gives one key.

    Args:
        version: The UUID version to require, or None to accept any version
    """

    def check(value: str) -> str:
        """Check a value is a UUID of the required version, returning it canonically.

        Raises:
            ValueError: If the value isn't a UUID, or is a UUID of another version
        """
        parsed = uuid.UUID(value)
        if version is None or parsed.version == version:
            return str(parsed)
        raise ValueError(
            f"UUID must be version {version}, not version {parsed.version}"
        )

    return pydantic.AfterValidator(check)


# A UUID of any version stored as text, with no default
type UUID = Annotated[str, _uuid_validator(None)]

# UUIDs of a single version stored as text, with no default
type UUID1 = Annotated[str, _uuid_validator(1)]
type UUID3 = Annotated[str, _uuid_validator(3)]
type UUID4 = Annotated[str, _uuid_validator(4)]
type UUID5 = Annotated[str, _uuid_validator(5)]
type UUID6 = Annotated[str, _uuid_validator(6)]
type UUID7 = Annotated[str, _uuid_validator(7)]
type UUID8 = Annotated[str, _uuid_validator(8)]

# Defaulting UUIDs are plain aliases, as `type` drops defaults. Versions 3 and 5 hash a
# namespace and name, so they have no default.
UUIDDefault = Annotated[UUID, pydantic.Field(default_factory=lambda: str(uuid.uuid4()))]
UUID1Default = Annotated[
    UUID1, pydantic.Field(default_factory=lambda: str(uuid.uuid1()))
]
UUID4Default = Annotated[
    UUID4, pydantic.Field(default_factory=lambda: str(uuid.uuid4()))
]
UUID6Default = Annotated[
    UUID6, pydantic.Field(default_factory=lambda: str(uuid.uuid6()))
]
UUID7Default = Annotated[
    UUID7, pydantic.Field(default_factory=lambda: str(uuid.uuid7()))
]
UUID8Default = Annotated[
    UUID8, pydantic.Field(default_factory=lambda: str(uuid.uuid8()))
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
    "UUID",
    "UUID1",
    "UUID3",
    "UUID4",
    "UUID5",
    "UUID6",
    "UUID7",
    "UUID8",
    "Datetime",
    "DatetimeNow",
    "Email",
    "Id",
    "Telephone",
    "UKAddress",
    "UUID1Default",
    "UUID4Default",
    "UUID6Default",
    "UUID7Default",
    "UUID8Default",
    "UUIDDefault",
]
