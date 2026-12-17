# Types

`pynamo.types` holds field types and small sub-models that come up in most applications. Each one is safe to write to DynamoDB as pydantic dumps it, so a model built from them can be `put` without converting its attributes first, and each maps to a GraphQL scalar in [`pynamo.api`](api.md). A value that breaks a type's rules raises `pydantic.ValidationError` when the model is built, as any invalid field does; in a resolver's arguments it raises `ArgumentError`.

```python
from pynamo.models import DynamoModel, single_table_indexes
from pynamo.types import (
    UUID4,
    Datetime,
    DatetimeNow,
    Email,
    Id,
    Telephone,
    UKAddress,
    UUID4Default,
)


class Customer(DynamoModel):
    customer_id: UUID4Default
    account_ref: Id
    referrer_id: UUID4 | None = None
    email: Email
    telephone: Telephone | None = None
    address: UKAddress | None = None
    last_seen: Datetime | None = None
    created: DatetimeNow

    class Meta:
        indexes = single_table_indexes(base=("CUSTOMER#{customer_id}", "CUSTOMER"))


customer = Customer(account_ref="ACME-0042", email="ada@example.com").put()
```

## `Datetime`

A timezone-aware `datetime`, converted to UTC when it's validated and stored as an ISO 8601 string, e.g. `2026-01-02T03:04:05+00:00`. The offset it was given with is lost, so `12:00+02:00` is read back as `10:00+00:00`. A naive datetime is rejected rather than assumed to be UTC, as its moment in time is unknown. A plain `datetime` field is also stored as ISO 8601 text, but keeps the offset it was given, or none, so mixed offsets don't sort in time order. Because every value is UTC, the text sorts in time order, so a `Datetime` can be used in a sort key template such as `"ORDER#{placed}"`, where it's written in the same form as the stored attribute. In GraphQL it's an `AWSDateTime`.

## `DatetimeNow`

A `Datetime` that defaults to the time the model is constructed, for fields such as `created`.

## `UUID` and `UUIDDefault`

A UUID of any version, for fields that hold UUIDs without caring which version. It holds a `str`, not a `uuid.UUID`, as DynamoDB and key templates need text. A value is rewritten in lowercase hyphenated form, so one ID always builds one key. It has no default, so leaving it out is an error; for an optional ID, write `UUID | None = None`. `UUIDDefault` defaults to a new random (version 4) UUID. In GraphQL both are an `ID`.

## `UUID1` to `UUID8`

UUIDs of one version, stored as text like `UUID`. A value given to one must be a UUID of that version. None has a default; their `...Default` variants generate a new value where one can be made from nothing:

| Type | Version | Default variant |
| --- | --- | --- |
| `UUID1` | Time and MAC address | `UUID1Default` |
| `UUID3` | MD5 hash of a namespace and name | None |
| `UUID4` | Random | `UUID4Default` |
| `UUID5` | SHA-1 hash of a namespace and name | None |
| `UUID6` | Time and MAC address, ordered by time | `UUID6Default` |
| `UUID7` | Unix time and random bits, ordered by time | `UUID7Default` |
| `UUID8` | Custom; random by default | `UUID8Default` |

`UUID7` sorts in the order it was made, so it suits a sort key where newer items should come last. Versions 1 and 6 hold the time they were made and, by default, the generating host's MAC address, so prefer `UUID7` for time-ordered IDs shown to clients. `UUID3` and `UUID5` are hashes of a namespace and a name the model doesn't know, so build them with `uuid.uuid3()` or `uuid.uuid5()`. There's no `UUID2`, as Python can't make or tell apart version 2 UUIDs; `UUID` accepts them. In GraphQL each is an `ID`.

## `Id`

An identifier with no fixed format, for IDs that come from somewhere else, such as another system's reference or a slug. It must be non-empty and can't contain whitespace or `#`, the separator used in key templates, as an `Id` holding one could make two keys look alike, e.g. `ORDER#a#b`. Use `str` for identifiers that need either. It has no default. In GraphQL it's an `ID`.

## `Email` and `Telephone`

Strings checked for their basic shape. An `Email` is `local@domain.tld`, and a `Telephone` is 6 to 20 digits, spaces, brackets and dashes with an optional leading `+`. The patterns are simple, so they accept addresses and numbers that don't exist.

## `UKAddress`

A UK postal address, stored as a map: `line_1`, an optional `line_2`, `town`, an optional `county` and `postcode`. The postcode isn't checked against the postcode format.
