"""Tests for the shared field types in `pynamo.types`."""

import datetime
import uuid
from typing import Any
from unittest.mock import Mock

import pydantic
import pytest

from pynamo.models import DynamoModel, single_table_indexes
from pynamo.types import (
    UUID,
    UUID1,
    UUID3,
    UUID4,
    UUID5,
    UUID6,
    UUID7,
    UUID8,
    Datetime,
    DatetimeNow,
    Email,
    Id,
    Telephone,
    UKAddress,
    UUID1Default,
    UUID4Default,
    UUID6Default,
    UUID7Default,
    UUID8Default,
    UUIDDefault,
)

# Two hours ahead of UTC, so conversion to UTC is visible
_PLUS_TWO = datetime.timezone(datetime.timedelta(hours=2))


class Record(pydantic.BaseModel):
    """A model with one field of each type."""

    record_id: UUID4Default
    external_id: Id = "external"
    at: Datetime = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    created: DatetimeNow
    email: Email = "someone@example.com"
    telephone: Telephone = "+44 (0)20 7946 0000"


class Booking(DynamoModel):
    """A stored model whose sort key is built from a Datetime."""

    booking_id: UUID4Default
    starts: Datetime

    class Meta:
        indexes = single_table_indexes(base=("BOOKING#{booking_id}", "STARTS#{starts}"))


def test_datetime_is_converted_to_utc():
    record = Record(at=datetime.datetime(2026, 1, 1, 12, tzinfo=_PLUS_TWO))
    assert record.at == datetime.datetime(2026, 1, 1, 10, tzinfo=datetime.UTC)
    assert record.at.tzinfo is datetime.UTC


def test_naive_datetime_is_rejected():
    with pytest.raises(pydantic.ValidationError, match="timezone-aware"):
        Record(at=datetime.datetime(2026, 1, 1))


def test_datetime_is_dumped_as_iso_text_and_read_back():
    record = Record(at=datetime.datetime(2026, 1, 1, 12, tzinfo=_PLUS_TWO))
    dumped = record.model_dump()
    assert dumped["at"] == "2026-01-01T10:00:00+00:00"
    assert dumped["created"] == record.created.isoformat()
    assert Record.model_validate(dumped) == record


def test_defaults_are_generated_per_instance():
    first, second = Record(), Record()
    assert first.record_id != second.record_id
    assert uuid.UUID(first.record_id).version == 4
    assert first.created.tzinfo is datetime.UTC
    assert first.created <= second.created


@pytest.mark.parametrize(
    "value",
    [
        "0C3E5D2A-1B4F-4A6E-8C9D-0E1F2A3B4C5D",
        "0c3e5d2a1b4f4a6e8c9d0e1f2a3b4c5d",
    ],
)
def test_uuid4_is_made_canonical(value: str):
    assert Record(record_id=value).record_id == "0c3e5d2a-1b4f-4a6e-8c9d-0e1f2a3b4c5d"


@pytest.mark.parametrize("value", ["not-a-uuid", str(uuid.uuid1()), ""])
def test_uuid4_rejects_other_values(value: str):
    with pytest.raises(pydantic.ValidationError):
        Record(record_id=value)


# A sample value of each UUID version the stdlib can make, by version
_NAMESPACE = uuid.NAMESPACE_DNS
_SAMPLES = {
    1: uuid.uuid1(),
    3: uuid.uuid3(_NAMESPACE, "example.com"),
    4: uuid.uuid4(),
    5: uuid.uuid5(_NAMESPACE, "example.com"),
    6: uuid.uuid6(),
    7: uuid.uuid7(),
    8: uuid.uuid8(),
}

# Each versioned type, and its defaulting variant where it has one, by version
_VERSIONED = {1: UUID1, 3: UUID3, 4: UUID4, 5: UUID5, 6: UUID6, 7: UUID7, 8: UUID8}
_DEFAULTING = {
    1: UUID1Default,
    4: UUID4Default,
    6: UUID6Default,
    7: UUID7Default,
    8: UUID8Default,
}


@pytest.mark.parametrize("version", _VERSIONED)
def test_versioned_uuid_accepts_its_version_in_canonical_form(version: int):
    adapter = pydantic.TypeAdapter(_VERSIONED[version])
    sample = _SAMPLES[version]
    assert adapter.validate_python(str(sample).upper()) == str(sample)
    assert adapter.validate_python(sample.hex) == str(sample)


@pytest.mark.parametrize("version", _VERSIONED)
def test_versioned_uuid_rejects_other_versions(version: int):
    adapter = pydantic.TypeAdapter(_VERSIONED[version])
    for other, sample in _SAMPLES.items():
        if other == version:
            continue
        with pytest.raises(pydantic.ValidationError, match=f"version {version}"):
            adapter.validate_python(str(sample))


@pytest.mark.parametrize("version", _DEFAULTING)
def test_defaulting_uuid_generates_its_version(version: int):
    model = pydantic.create_model("Generated", value=_DEFAULTING[version])
    first, second = model().model_dump()["value"], model().model_dump()["value"]
    assert first != second
    assert uuid.UUID(first).version == version


@pytest.mark.parametrize("annotation", [*_VERSIONED.values(), UUID])
def test_non_defaulting_uuids_have_no_default(annotation: Any):
    model = pydantic.create_model("Required", value=annotation)
    with pytest.raises(pydantic.ValidationError, match="Field required"):
        model()


@pytest.mark.parametrize("sample", _SAMPLES.values())
def test_uuid_accepts_any_version_in_canonical_form(sample: uuid.UUID):
    adapter = pydantic.TypeAdapter(UUID)
    assert adapter.validate_python(str(sample).upper()) == str(sample)


@pytest.mark.parametrize("value", ["not-a-uuid", ""])
def test_uuid_rejects_non_uuid_text(value: str):
    with pytest.raises(pydantic.ValidationError):
        pydantic.TypeAdapter(UUID).validate_python(value)


def test_uuid_default_generates_version_4():
    model = pydantic.create_model("Generated", value=UUIDDefault)
    first, second = model().model_dump()["value"], model().model_dump()["value"]
    assert first != second
    assert uuid.UUID(first).version == 4


class Reference(pydantic.BaseModel):
    """A model with a required and an optional UUID4."""

    owner_id: UUID4
    parent_id: UUID4 | None = None


def test_uuid4_has_no_default():
    with pytest.raises(pydantic.ValidationError) as error:
        Reference.model_validate({})
    assert [(e["loc"], e["type"]) for e in error.value.errors()] == [
        (("owner_id",), "missing")
    ]


def test_required_and_optional_uuid4_are_validated():
    value = "0C3E5D2A-1B4F-4A6E-8C9D-0E1F2A3B4C5D"
    assert Reference(owner_id=value).owner_id == value.lower()
    assert Reference(owner_id=value).parent_id is None
    assert Reference(owner_id=value, parent_id=value).parent_id == value.lower()
    with pytest.raises(pydantic.ValidationError):
        Reference(owner_id=value, parent_id="not-a-uuid")


@pytest.mark.parametrize("value", ["", "has space", "has#hash", "tab\there"])
def test_id_rejects_empty_whitespace_and_separator(value: str):
    with pytest.raises(pydantic.ValidationError):
        Record(external_id=value)


@pytest.mark.parametrize("value", ["no-at-sign", "two@@example.com", "a@b", "a b@c.d"])
def test_email_rejects_malformed_addresses(value: str):
    with pytest.raises(pydantic.ValidationError):
        Record(email=value)


@pytest.mark.parametrize(
    "value", ["12345", "phone", "+44 20 7946 0000 0000 00", "1+2345678"]
)
def test_telephone_rejects_malformed_numbers(value: str):
    with pytest.raises(pydantic.ValidationError):
        Record(telephone=value)


def test_uk_address_optional_lines_default_to_none():
    address = UKAddress(line_1="1 High Street", town="London", postcode="SW1A 1AA")
    assert address.line_2 is None
    assert address.county is None


def test_datetime_key_matches_the_stored_attribute():
    table = Mock()
    starts = datetime.datetime(2026, 3, 1, 9, tzinfo=_PLUS_TWO)
    booking = Booking(starts=starts).put(table)

    # The key and the attribute hold the same UTC text, which boto3 can serialise
    item = table.put_item.call_args.kwargs["Item"]
    assert item["starts"] == "2026-03-01T07:00:00+00:00"
    assert item["SK"] == "STARTS#2026-03-01T07:00:00+00:00"
    assert item["PK"] == f"BOOKING#{booking.booking_id}"
