"""Stand-in for models defined in a separate package, such as an app's `shared_models`.

Loaded under its own module name by `test_shared_models.py`, so the schema sees classes
from a module it didn't define, written with postponed annotations as such packages
often are.
"""

from __future__ import annotations

import datetime
import decimal
import enum

import pydantic


class Status(enum.Enum):
    """Whether a piece of equipment is in service."""

    ACTIVE = "active"
    RETIRED = "retired"


class Inspection(pydantic.BaseModel):
    """An inspection of a piece of equipment.

    Attributes:
        inspected_at: When the inspection took place
        due_on: When the next inspection is due
    """

    inspected_at: datetime.datetime
    due_on: datetime.date
    passed: bool
    notes: str | None = None


class Equipment(pydantic.BaseModel):
    """A piece of fire safety equipment."""

    serial: str
    status: Status
    cost: decimal.Decimal
    inspections: list[Inspection] = []
    last_inspection: Inspection | None = None
    metadata: dict[str, str] = {}


class NewEquipment(pydantic.BaseModel):
    """The details given when registering equipment."""

    serial: str
    status: Status = Status.ACTIVE
    installed_on: datetime.date | None = None
