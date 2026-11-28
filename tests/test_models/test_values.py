"""Tests for converting floats and datetimes into types boto3 sends, `pynamo.models.values`."""

import datetime
import decimal
from typing import Any, ClassVar

import pydantic
from boto3.dynamodb.conditions import ConditionBase, ConditionExpressionBuilder

from pynamo.models import DynamoModel, KeyPair, PrimaryIndex, single_table_indexes
from pynamo.models.conditions import GreaterThan, In
from pynamo.models.values import to_dynamo

TAKEN = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)
"""When the reading was taken."""

TAKEN_TEXT = "2026-01-02T03:04:05+00:00"
"""`TAKEN` as it's stored."""


class Reading(DynamoModel):
    """A sensor reading with float and datetime attributes, keyed by when it was taken."""

    sensor_id: str
    taken: datetime.datetime
    value: float
    history: list[float] = pydantic.Field(default_factory=list)
    calibrated: datetime.date | None = None

    class Meta:
        indexes = single_table_indexes(base=("SENSOR#{sensor_id}", "READING#{taken}"))


class Level(DynamoModel):
    """A tank level whose sort key is its float column."""

    tank_id: str
    level: float

    class Meta:
        indexes: ClassVar[list] = [PrimaryIndex(KeyPair("tank_id"), KeyPair("level"))]


def _condition_values(
    condition: ConditionBase, is_key_condition: bool = False
) -> list[Any]:
    """Get the values a condition sends to DynamoDB, in placeholder order."""
    built = ConditionExpressionBuilder().build_expression(
        condition, is_key_condition=is_key_condition
    )
    return list(built.attribute_value_placeholders.values())


def _stored_reading() -> dict[str, Any]:
    """Get a reading's item as DynamoDB returns it, with numbers as Decimals."""
    return {
        "PK": "SENSOR#s1",
        "SK": f"READING#{TAKEN_TEXT}",
        "sensor_id": "s1",
        "taken": TAKEN_TEXT,
        "value": decimal.Decimal("0.1"),
        "history": [decimal.Decimal("1.5")],
        "calibrated": "2025-12-01",
    }


def test_floats_become_decimals_of_their_shortest_text():
    assert to_dynamo(0.1) == decimal.Decimal("0.1")
    assert to_dynamo(1e-20) == decimal.Decimal("1e-20")


def test_datetimes_dates_and_times_become_iso_text():
    assert to_dynamo(TAKEN) == TAKEN_TEXT
    assert to_dynamo(datetime.date(2026, 1, 2)) == "2026-01-02"
    assert to_dynamo(datetime.time(3, 4, 5)) == "03:04:05"


def test_containers_are_converted_recursively():
    value = {"a": [0.5, (TAKEN,)], "b": {1.5}, "c": frozenset({2.5})}

    assert to_dynamo(value) == {
        "a": [decimal.Decimal("0.5"), [TAKEN_TEXT]],
        "b": {decimal.Decimal("1.5")},
        "c": {decimal.Decimal("2.5")},
    }


def test_other_values_are_unchanged():
    for value in (True, 1, decimal.Decimal("1.5"), "text", b"bytes", None):
        assert to_dynamo(value) is value


def test_put_stores_floats_as_decimals_and_datetimes_as_iso_text(table):
    reading = Reading(
        sensor_id="s1",
        taken=TAKEN,
        value=0.1,
        history=[1.5],
        calibrated=datetime.date(2025, 12, 1),
    )

    reading.put(table)

    assert table.put_item.call_args.kwargs["Item"] == _stored_reading()


def test_put_after_get_sends_nothing_when_unchanged(table):
    table.get_item.return_value = {"Item": _stored_reading()}
    reading = Reading.get({"sensor_id": "s1", "taken": TAKEN}, table=table)

    # The stored item validates back into floats and datetimes
    assert reading.value == 0.1
    assert reading.taken == TAKEN

    reading.put()

    table.update_item.assert_not_called()
    table.put_item.assert_not_called()


def test_get_builds_template_keys_from_datetimes(table):
    table.get_item.return_value = {"Item": _stored_reading()}

    Reading.get({"sensor_id": "s1", "taken": TAKEN}, table=table)

    assert table.get_item.call_args.kwargs["Key"] == {
        "PK": "SENSOR#s1",
        "SK": f"READING#{TAKEN_TEXT}",
    }


def test_update_sends_converted_values(table):
    table.update_item.return_value = {"Attributes": _stored_reading()}

    Reading.update(
        {"sensor_id": "s1", "taken": TAKEN},
        {"value": 0.1, "history": [1.5], "calibrated": datetime.date(2025, 12, 1)},
        table=table,
    )

    values = table.update_item.call_args.kwargs["ExpressionAttributeValues"]
    assert sorted(values.values(), key=str) == sorted(
        [decimal.Decimal("0.1"), [decimal.Decimal("1.5")], "2025-12-01"], key=str
    )


def test_query_filters_compare_against_converted_values(table):
    next(
        Reading.query(
            {
                "sensor_id": "s1",
                "value": GreaterThan(1.5),
                "calibrated": datetime.date(2025, 12, 1),
            },
            table=table,
        )
    )

    filter_expression = table.query.call_args.kwargs["FilterExpression"]
    assert _condition_values(filter_expression) == [
        decimal.Decimal("1.5"),
        "2025-12-01",
    ]


def test_scan_converts_every_comparator_operand(table):
    next(Reading.scan({"value": In((0.5, 1.5))}, table=table))

    filter_expression = table.scan.call_args.kwargs["FilterExpression"]
    assert _condition_values(filter_expression)[-2:] == [
        decimal.Decimal("0.5"),
        decimal.Decimal("1.5"),
    ]


def test_template_key_conditions_keep_the_original_operand(table):
    next(Reading.query({"sensor_id": "s1", "taken": GreaterThan(TAKEN)}, table=table))

    # The datetime is formatted into the key text, not converted first
    key_condition = table.query.call_args.kwargs["KeyConditionExpression"]
    assert _condition_values(key_condition, is_key_condition=True) == [
        "SENSOR#s1",
        f"READING#{TAKEN_TEXT}\x00",
        "READING#\U0010ffff",
    ]


def test_float_column_keys_are_sent_as_decimals(table):
    table.get_item.return_value = {
        "Item": {"tank_id": "t1", "level": decimal.Decimal("0.1")}
    }

    Level.get({"tank_id": "t1", "level": 0.1}, table=table)
    next(Level.query({"tank_id": "t1", "level": GreaterThan(0.5)}, table=table))

    assert table.get_item.call_args.kwargs["Key"] == {
        "tank_id": "t1",
        "level": decimal.Decimal("0.1"),
    }
    key_condition = table.query.call_args.kwargs["KeyConditionExpression"]
    assert _condition_values(key_condition, is_key_condition=True) == [
        "t1",
        decimal.Decimal("0.5"),
    ]
