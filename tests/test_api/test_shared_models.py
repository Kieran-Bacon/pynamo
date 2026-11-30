"""Tests that models from another package map to the schema without changes."""

import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

from pynamo.api import Router


@pytest.fixture(scope="module")
def shared_models() -> Iterator[ModuleType]:
    """Load `shared_models.py` as a module of its own, as another package would be."""
    path = Path(__file__).with_name("shared_models.py")
    spec = importlib.util.spec_from_file_location("shared_models", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Postponed annotations are resolved through the module's entry in sys.modules
    sys.modules["shared_models"] = module
    spec.loader.exec_module(module)
    yield module
    del sys.modules["shared_models"]


@pytest.fixture
def router(shared_models) -> Router:
    """A router whose resolvers take and return the shared models."""
    router = Router()
    Equipment = shared_models.Equipment
    NewEquipment = shared_models.NewEquipment
    Status = shared_models.Status

    @router.query()
    def equipment(status: Status | None = None) -> list[Equipment]:
        """List equipment, optionally by status."""
        return []

    @router.mutation()
    def register(details: NewEquipment) -> Equipment:
        """Register a piece of equipment."""
        return Equipment(serial=details.serial, status=details.status, cost=0)

    return router


def test_shared_models_map_to_appsync_types(router):
    sdl = router.sdl()

    assert "equipment(status: Status): [Equipment!]!" in sdl
    assert "register(details: NewEquipmentInput!): Equipment!" in sdl
    for expected in [
        "enum Status {\n  ACTIVE\n  RETIRED\n}",
        "  status: Status!\n",
        "  cost: Float!\n",
        "  inspections: [Inspection!]!\n",
        "  lastInspection: Inspection\n",
        "  metadata: AWSJSON!\n",
        '  """When the inspection took place"""\n  inspectedAt: AWSDateTime!\n',
        '  """When the next inspection is due"""\n  dueOn: AWSDate!\n',
        "  notes: String\n",
        "input NewEquipmentInput {",
        "  installedOn: AWSDate\n",
    ]:
        assert expected in sdl


def test_shared_models_are_decoded_and_encoded(router, shared_models):
    event = {
        "arguments": {"details": {"serial": "E1", "status": "RETIRED"}},
        "identity": None,
        "source": None,
        "request": {"headers": {}},
        "info": {
            "parentTypeName": "Mutation",
            "fieldName": "register",
            "variables": {},
            "selectionSetList": ["serial", "status"],
            "selectionSetGraphQL": "",
        },
        "prev": None,
        "stash": {},
    }

    assert router(event) == {"serial": "E1", "status": "RETIRED"}
