"""Conversion of Python values into the types boto3 can send to DynamoDB.

boto3's serializer only accepts `int` and `Decimal` numbers and has no date or time
type, so `float`s and `datetime`s in an item, key or filter make the request fail.
`to_dynamo` converts them, and is applied to everything a model sends: written items,
key values and filter operands. What DynamoDB returns already validates back into the
model's types, so reads need no conversion.
"""

import datetime
import decimal
from collections.abc import Mapping
from typing import Any


def to_dynamo(value: Any) -> Any:
    """Convert a value, and any values it contains, into types boto3 can serialise.

    A `float` becomes a `Decimal` of its shortest round-tripping text, so `0.1` is
    stored as `0.1`, not its binary expansion. Datetimes, dates and times become their
    `isoformat()` text, as key templates write them. Mappings, lists, tuples and sets
    are rebuilt with their contents converted; everything else is returned unchanged.
    """
    # bool isn't a float subclass, so True and False are left as they are
    if isinstance(value, float):
        return decimal.Decimal(repr(value))

    # datetime is a date subclass, so this covers datetimes, dates and times
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()

    # Containers are rebuilt so nested floats and datetimes are converted too
    if isinstance(value, Mapping):
        return {key: to_dynamo(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_dynamo(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return {to_dynamo(item) for item in value}
    return value
