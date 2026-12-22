"""Tests for partial updates with `DynamoModel.update`, `.patch` and `pynamo.models.updates`."""

import traceback

import botocore.exceptions
import pydantic
import pytest

from pynamo.models import (
    DynamoModel,
    ItemNotFoundError,
    MissingAttributeError,
    single_table_indexes,
)
from pynamo.models.updates import Increment


class Identity(pydantic.BaseModel):
    """A nested model, for partial updates."""

    username: str | None
    email: str | None = pydantic.Field(alias="Email")

    @pydantic.field_validator("username")
    @classmethod
    def _lower(cls, value: str | None) -> str | None:
        """Store usernames in lower case."""
        return value.lower() if value is not None else None


class Account(DynamoModel):
    """An account with a global index built from several attributes."""

    account_id: str
    plan: str
    region: str
    likes: int = pydantic.Field(default=0, ge=0)
    identity: Identity | None = None

    class Meta:
        indexes = single_table_indexes(
            base=("ACCOUNT#{account_id}", "ACCOUNT"),
            global_indexes=[("PLAN#{plan}", "REGION#{region}#{account_id}#{plan}")],
        )

    @pydantic.model_validator(mode="after")
    def _check_region(self) -> Account:
        """A model validator that would fail on a partially validated model."""
        if self.region not in {"eu", "us"}:
            raise ValueError("unknown region")
        return self


ACCOUNT_ITEM = Account(account_id="a1", plan="free", region="eu").model_dump(
    by_alias=True
)
"""The stored item DynamoDB returns after each update."""

ACCOUNT_KEY = {"account_id": "a1"}
"""The attribute values account a1's primary key is built from."""


@pytest.fixture
def table(table):
    """A mock table whose updates return `ACCOUNT_ITEM`."""
    table.update_item.return_value = {"Attributes": ACCOUNT_ITEM}
    return table


@pytest.fixture
def update(table):
    """Update account a1 and get the arguments sent, with placeholders inlined."""

    def update(changes):
        Account.update(ACCOUNT_KEY, changes, table=table)
        arguments = table.update_item.call_args.kwargs
        expression = arguments["UpdateExpression"]
        # Replace longest placeholders first so #u10 is not clobbered by #u1
        placeholders = arguments["ExpressionAttributeNames"] | {
            key: repr(value)
            for key, value in arguments["ExpressionAttributeValues"].items()
        }
        for placeholder in sorted(placeholders, key=len, reverse=True):
            expression = expression.replace(placeholder, placeholders[placeholder])
        return arguments, expression

    return update


def test_sets_validated_values_on_an_existing_item(update, render):
    arguments, expression = update({"likes": "3"})
    assert expression == "SET likes = 3"
    assert arguments["Key"] == {"PK": "ACCOUNT#a1", "SK": "ACCOUNT"}
    assert render(arguments["ConditionExpression"]) == "attribute_exists(PK)"
    assert arguments["ReturnValues"] == "ALL_NEW"


def test_returns_the_updated_model_attached_and_checkpointed(table):
    account = Account.update(ACCOUNT_KEY, {"likes": 1}, table=table)
    assert account.model_dump() == Account.model_validate(ACCOUNT_ITEM).model_dump()
    assert account._table is table
    assert account._checkpoint is not None


@pytest.mark.parametrize(
    "changes",
    [
        {"likes": "ann@private.example"},
        # A nested model that isn't a DynamoModel, updated partially and replaced whole
        {"identity": {"username": ["ann@private.example"]}},
        {"identity": ["ann@private.example"]},
    ],
)
def test_invalid_values_are_not_quoted(table, changes):
    with pytest.raises(pydantic.ValidationError) as raised:
        Account.update(ACCOUNT_KEY, changes, table=table)

    logged = "".join(traceback.format_exception(raised.value))
    assert "ann@private.example" not in logged


def test_invalid_values_and_unknown_fields_are_rejected(table):
    with pytest.raises(pydantic.ValidationError):
        Account.update(ACCOUNT_KEY, {"likes": -1}, table=table)
    with pytest.raises(TypeError, match="colour"):
        Account.update(ACCOUNT_KEY, {"colour": "red"}, table=table)
    with pytest.raises(TypeError, match="nickname"):
        Account.update(ACCOUNT_KEY, {"identity": {"nickname": "x"}}, table=table)
    table.update_item.assert_not_called()


def test_model_validators_are_not_run_on_the_partial_update(update):
    _, expression = update({"likes": 2})
    assert expression == "SET likes = 2"


def test_mappings_update_only_the_named_nested_keys(update):
    _, expression = update({"identity": {"username": "NEW", "email": None}})
    assert expression == "SET identity.username = 'new', identity.Email = None"


def test_model_instances_replace_the_attribute(update):
    _, expression = update({"identity": Identity(username="New", Email="a@b.c")})
    assert expression == "SET identity = {'username': 'new', 'Email': 'a@b.c'}"


def test_increment_starts_missing_attributes_at_zero(update):
    _, expression = update({"likes": Increment(2)})
    assert expression == "SET likes = if_not_exists(likes, 0) + 2"


@pytest.mark.parametrize("amount", [1.5, "1", True])
def test_increment_amounts_must_be_ints_or_decimals(amount):
    with pytest.raises(TypeError, match="int or Decimal"):
        Increment(amount)


def test_index_keys_built_from_updated_attributes_are_rewritten(update):
    _, expression = update({"plan": "pro", "region": "us"})
    assert expression == (
        "SET plan = 'pro', region = 'us', GSI1PK = 'PLAN#pro', "
        "GSI1SK = 'REGION#us#a1#pro'"
    )


def test_index_keys_need_every_attribute_they_are_built_from(table):
    with pytest.raises(MissingAttributeError, match="missing attribute"):
        Account.update(ACCOUNT_KEY, {"region": "us"}, table=table)
    table.update_item.assert_not_called()


class Document(DynamoModel):
    """A document with a sparse index on its optional client."""

    document_id: str
    title: str
    client_id: str | None = None

    class Meta:
        indexes = single_table_indexes(
            base=("DOCUMENT#{document_id}", "DOCUMENT"),
            global_indexes=[("CLIENT#{client_id}", "DOCUMENT#{title}")],
        )


DOCUMENT_KEY = {"document_id": "d1"}
"""The attribute values document d1's primary key is built from."""


def test_a_none_value_removes_every_key_of_a_sparse_index(table):
    table.update_item.return_value = {"Attributes": {"document_id": "d1", "title": "t"}}

    # Removing the keys doesn't need the index's other attributes
    Document.update(DOCUMENT_KEY, {"client_id": None}, table=table)
    arguments = table.update_item.call_args.kwargs
    assert arguments["UpdateExpression"] == "SET #u0 = :u0 REMOVE #u1, #u2"
    assert arguments["ExpressionAttributeNames"] == {
        "#u0": "client_id",
        "#u1": "GSI1PK",
        "#u2": "GSI1SK",
    }


def test_a_value_rewrites_every_key_of_a_sparse_index(table):
    table.update_item.return_value = {
        "Attributes": {"document_id": "d1", "title": "t", "client_id": "c1"}
    }

    # The item may have been left out of the index, so both keys are written
    Document.update(DOCUMENT_KEY, {"client_id": "c1", "title": "t"}, table=table)
    assert table.update_item.call_args.kwargs["ExpressionAttributeValues"] == {
        ":u0": "c1",
        ":u1": "t",
        ":u2": "CLIENT#c1",
        ":u3": "DOCUMENT#t",
    }

    # So every attribute of the index is needed, not just those of the changed key
    with pytest.raises(MissingAttributeError, match="missing attribute"):
        Document.update(DOCUMENT_KEY, {"client_id": "c2"}, table=table)


def test_primary_key_attributes_cannot_be_changed(table):
    with pytest.raises(
        ValueError, match="can't update primary key attribute.*account_id"
    ):
        Account.update(ACCOUNT_KEY, {"account_id": "a2"}, table=table)
    table.update_item.assert_not_called()


def test_an_update_needs_changes(table):
    with pytest.raises(ValueError, match="at least one change"):
        Account.update(ACCOUNT_KEY, {}, table=table)
    with pytest.raises(ValueError, match="at least one change"):
        Account.update(ACCOUNT_KEY, table=table)
    table.update_item.assert_not_called()


def test_an_update_needs_no_key_when_the_key_uses_no_attributes(table):
    class Settings(DynamoModel):
        theme: str

        class Meta:
            indexes = single_table_indexes(base=("SETTINGS", "SETTINGS"))

    table.update_item.return_value = {"Attributes": {"theme": "dark"}}

    assert Settings.update(changes={"theme": "dark"}, table=table).theme == "dark"
    assert table.update_item.call_args.kwargs["Key"] == {
        "PK": "SETTINGS",
        "SK": "SETTINGS",
    }


def test_an_update_without_a_key_still_requires_the_key_attributes(table):
    with pytest.raises(MissingAttributeError, match="missing attribute"):
        Account.update(changes={"likes": 1}, table=table)
    table.update_item.assert_not_called()


def test_a_missing_item_is_a_key_error(table):
    table.update_item.side_effect = botocore.exceptions.ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "no"}},
        "UpdateItem",
    )
    with pytest.raises(ItemNotFoundError, match="Could not find entry"):
        Account.update(ACCOUNT_KEY, {"likes": 1}, table=table)


def test_patch_updates_the_models_item_and_takes_the_stored_state(table):
    account = Account(account_id="a1", plan="pro", region="us").attach(table)
    table.update_item.return_value = {"Attributes": ACCOUNT_ITEM | {"likes": 4}}

    assert account.patch({"likes": Increment(1)}) is account

    # The update is found by the model's key and applied by DynamoDB
    arguments = table.update_item.call_args.kwargs
    assert arguments["Key"] == {"PK": "ACCOUNT#a1", "SK": "ACCOUNT"}
    assert "if_not_exists" in arguments["UpdateExpression"]

    # Unsaved local values are replaced by the stored item
    assert (account.plan, account.region, account.likes) == ("free", "eu", 4)
    assert account._table is table
    assert account._checkpoint == account._item()


def test_patch_attaches_the_model_to_the_table_given(table):
    account = Account(account_id="a1", plan="free", region="eu")

    account.patch({"likes": 1}, table=table)

    assert account._table is table
    assert account._checkpoint is not None


def test_patch_rejects_invalid_changes_without_changing_the_model(table):
    account = Account(account_id="a1", plan="free", region="eu").attach(table)

    with pytest.raises(pydantic.ValidationError):
        account.patch({"likes": -1})

    table.update_item.assert_not_called()
    assert account.likes == 0


def test_patch_of_a_missing_item_is_a_key_error(table):
    table.update_item.side_effect = botocore.exceptions.ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "no"}},
        "UpdateItem",
    )
    account = Account(account_id="a1", plan="free", region="eu")

    with pytest.raises(ItemNotFoundError, match="Could not find entry"):
        account.patch({"likes": 1}, table=table)


# Putting mappings of models


class File(pydantic.BaseModel):
    """A file in a case."""

    name: str
    tags: list[str] = []


class Case(DynamoModel):
    """A case whose files are stored under an alias, beside dicts put whole."""

    case_id: str
    files: dict[str, File] = pydantic.Field(default={}, alias="Files")
    archive: dict[str, File | None] | None = None
    counts: dict[str, int] = pydantic.Field(default={})

    class Meta:
        indexes = single_table_indexes(base=("CASE#{case_id}", "CASE"))


@pytest.fixture
def read_case(table):
    """Read a separate copy of case c1, stored with the given attributes."""

    def read_case(**attributes) -> Case:
        item = {"PK": "CASE#c1", "SK": "CASE", "case_id": "c1", **attributes}
        table.get_item.return_value = {"Item": item}
        return Case.get({"case_id": "c1"}, table=table)

    return read_case


def _sent(table) -> tuple[str, list[str], list]:
    """Get the last update's expression, and its names and values in order."""
    arguments = table.update_item.call_args.kwargs
    return (
        arguments["UpdateExpression"],
        list(arguments["ExpressionAttributeNames"].values()),
        list(arguments.get("ExpressionAttributeValues", {}).values()),
    )


def test_put_changes_only_the_entries_that_differ(read_case, table):
    case = read_case(Files={"a": {"name": "a"}, "b": {"name": "b"}, "c": {"name": "c"}})
    case.files["a"].tags.append("new")
    del case.files["b"]
    # Keys may hold any characters, as they're sent as placeholders
    case.files["d.e #1"] = File(name="d")
    case.put()

    assert _sent(table) == (
        "SET #u0.#u1 = :u0, #u0.#u2 = :u1 REMOVE #u0.#u3",
        ["Files", "a", "d.e #1", "b"],
        [{"name": "a", "tags": ["new"]}, {"name": "d", "tags": []}],
    )

    # The new state is checkpointed, so putting again sends nothing
    case.put()
    table.update_item.assert_called_once()


def test_copies_adding_different_entries_do_not_touch_each_others(read_case, table):
    first, second = read_case(Files={}), read_case(Files={})
    first.files["a"] = File(name="a")
    second.files["b"] = File(name="b")

    first.put()
    entry = {"name": "a", "tags": []}
    assert _sent(table) == ("SET #u0.#u1 = :u0", ["Files", "a"], [entry])
    second.put()
    entry = {"name": "b", "tags": []}
    assert _sent(table) == ("SET #u0.#u1 = :u0", ["Files", "b"], [entry])


def test_put_removes_the_last_entry_leaving_an_empty_map(read_case, table):
    case = read_case(Files={"a": {"name": "a"}})
    case.files = {}
    case.put()

    assert _sent(table) == ("REMOVE #u0.#u1", ["Files", "a"], [])


def test_put_sets_a_mapping_the_item_does_not_hold_whole(read_case, table):
    # The item was stored before the field was added, so has no map to add entries to
    case = read_case()
    case.put()
    table.update_item.assert_not_called()

    case.files["a"] = File(name="a")
    case.put()
    a = {"name": "a", "tags": []}
    assert _sent(table) == ("SET #u0 = :u0", ["Files"], [{"a": a}])

    # The item now holds the map, so later entries are set alone
    case.files["b"] = File(name="b")
    case.put()
    b = {"name": "b", "tags": []}
    assert _sent(table) == ("SET #u0.#u1 = :u0", ["Files", "b"], [b])


def test_put_after_a_patch_creating_a_mapping_sets_entries_alone(read_case, table):
    # The patch creates the map, so the item holds it for the next put
    case = read_case()
    a = {"name": "a", "tags": []}
    stored = {"PK": "CASE#c1", "SK": "CASE", "case_id": "c1", "Files": {"a": a}}
    table.update_item.return_value = {"Attributes": stored}
    case.patch({"files": {"a": File(name="a")}})

    case.files["b"] = File(name="b")
    case.put()
    b = {"name": "b", "tags": []}
    assert _sent(table) == ("SET #u0.#u1 = :u0", ["Files", "b"], [b])


def test_a_whole_put_stores_every_mapping(table):
    case = Case(case_id="c1").attach(table).put()
    case.files["a"] = File(name="a")
    case.put()

    assert _sent(table)[:2] == ("SET #u0.#u1 = :u0", ["Files", "a"])


def test_put_sets_mappings_to_and_from_none_whole(read_case, table):
    case = read_case(archive=None)
    case.archive = {"a": None}
    case.put()
    assert _sent(table) == ("SET #u0 = :u0", ["archive"], [{"a": None}])

    case.archive = None
    case.put()
    assert _sent(table) == ("SET #u0 = :u0", ["archive"], [None])


def test_put_sets_other_dicts_whole(read_case, table):
    case = read_case(counts={"a": 1})
    case.counts["b"] = 2
    case.put()

    assert _sent(table) == ("SET #u0 = :u0", ["counts"], [{"a": 1, "b": 2}])
