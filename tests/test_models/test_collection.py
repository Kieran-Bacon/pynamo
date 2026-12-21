"""Tests for querying several models at once with `pynamo.models.collection`."""

from typing import ClassVar
from unittest.mock import Mock

import botocore.exceptions
import pytest

from pynamo.models import (
    DynamoModel,
    KeyPair,
    MissingAttributeError,
    PrimaryIndex,
    single_table_indexes,
)
from pynamo.models.collection import DynamoCollection
from pynamo.models.conditions import GreaterThanOrEqual


class User(DynamoModel):
    """A user's profile, stored in the user's partition."""

    user_id: str
    name: str

    class Meta:
        indexes = single_table_indexes(
            base=("USER#{user_id}", "PROFILE"),
            global_indexes=[("NAME#{name}", "USER")],
        )


class Post(DynamoModel):
    """A user's post, stored in the user's partition."""

    user_id: str
    post_id: str
    title: str

    class Meta:
        indexes = single_table_indexes(base=("USER#{user_id}", "POST#{post_id}"))


class Account(DynamoModel):
    """An account, whose partition is keyed on a differently named attribute."""

    owner_id: str

    class Meta:
        indexes = single_table_indexes(base=("USER#{owner_id}", "ACCOUNT"))


USER_ITEM = {"PK": "USER#u1", "SK": "PROFILE", "user_id": "u1", "name": "Ann"}
"""A stored `User`."""

POST_ITEM = {
    "PK": "USER#u1",
    "SK": "POST#p1",
    "user_id": "u1",
    "post_id": "p1",
    "title": "Hi",
}
"""A stored `Post`."""


# Construction


def test_collections_need_distinct_models():
    with pytest.raises(ValueError, match="at least one model"):
        DynamoCollection()
    with pytest.raises(ValueError, match="more than once"):
        DynamoCollection(User, User)


def test_collections_reject_overlapping_key_prefixes():
    class Draft(DynamoModel):
        """A draft whose sort key starts with the same text as a post's."""

        user_id: str
        draft_id: str

        class Meta:
            indexes = single_table_indexes(
                base=("USER#{user_id}", "POST#DRAFT#{draft_id}")
            )

    with pytest.raises(ValueError, match="Post and Draft have overlapping"):
        DynamoCollection(Post, Draft)


def test_collections_need_keys_stored_under_the_same_attributes():
    class Legacy(DynamoModel):
        """A model whose primary key attributes aren't named PK and SK."""

        user_id: str

        class Meta:
            indexes: ClassVar[list] = [
                PrimaryIndex(KeyPair("id", "USER#{user_id}"), KeyPair("SK", "LEGACY"))
            ]

    with pytest.raises(ValueError, match="same attributes"):
        DynamoCollection(User, Legacy)


# Query


def test_query_returns_each_item_as_its_model(table, render):
    table.query.return_value = {"Items": [USER_ITEM, POST_ITEM]}

    page = DynamoCollection(User, Post).query({"user_id": "u1"}, table=table)
    request = table.query.call_args.kwargs

    assert render(request["KeyConditionExpression"], is_key_condition=True) == (
        "PK = 'USER#u1'"
    )
    assert render(request["FilterExpression"]) == (
        "((begins_with(PK, 'USER#') AND begins_with(SK, 'PROFILE')) OR "
        "(begins_with(PK, 'USER#') AND begins_with(SK, 'POST#')))"
    )
    assert [type(model) for model in page.items] == [User, Post]
    assert page.items[1].model_dump() == {
        "user_id": "u1",
        "post_id": "p1",
        "title": "Hi",
    }
    assert all(model._table is table for model in page.items)


def test_query_collects_items_that_fail_validation(table):
    table.query.return_value = {"Items": [USER_ITEM, POST_ITEM | {"title": 1}]}

    page = DynamoCollection(User, Post).query({"user_id": "u1"}, table=table)

    assert [type(model) for model in page.items] == [User]
    assert page.errors[0].item["SK"] == "POST#p1"


def test_query_warns_of_invalid_items_without_their_values(table, caplog):
    table.query.return_value = {"Items": [USER_ITEM, POST_ITEM | {"title": 98765}]}

    DynamoCollection(User, Post).query({"user_id": "u1"}, table=table)

    # The item is named as its model, by its key and failing field, but not its value
    (record,) = [r for r in caplog.records if r.levelname == "WARNING"]
    message = record.getMessage()
    assert message.startswith("Invalid Post item {'PK': 'USER#u1', 'SK': 'POST#p1'}")
    assert "title (string_type)" in message
    assert "98765" not in message


def test_query_names_an_item_of_no_model_by_its_key_only(table):
    stray = {"PK": "USER#u1", "SK": "INVOICE#i1", "email": "ann@private.example"}
    table.query.return_value = {"Items": [stray]}

    with pytest.raises(ValueError, match="INVOICE#i1") as raised:
        DynamoCollection(User, Post).query({"user_id": "u1"}, table=table)
    assert "ann@private.example" not in str(raised.value)


def test_pages_are_read_by_model(table):
    second_post = POST_ITEM | {"SK": "POST#p2", "post_id": "p2"}
    table.query.return_value = {"Items": [USER_ITEM, POST_ITEM, second_post]}

    page = DynamoCollection(User, Post).query({"user_id": "u1"}, table=table)

    # Each model's items keep the order DynamoDB returned them in
    assert [user.name for user in page[User]] == ["Ann"]
    assert [post.post_id for post in page[Post]] == ["p1", "p2"]
    assert len(page.items) == 3


def test_pages_have_items_for_every_model_in_the_collection_only(table):
    table.query.return_value = {"Items": [USER_ITEM]}

    page = DynamoCollection(User, Post).query({"user_id": "u1"}, table=table)

    assert page[Post] == []
    with pytest.raises(KeyError, match="Account isn't in the collection"):
        page[Account]


def test_query_sends_one_request_and_returns_its_page(table):
    table.query.return_value = {"Items": [USER_ITEM], "LastEvaluatedKey": {"PK": "a"}}

    page = DynamoCollection(User, Post).query({"user_id": "u1"}, table=table)

    table.query.assert_called_once()
    assert page[User][0].name == "Ann"
    assert page.token == {"PK": "a"}


def test_query_pages_yields_a_page_per_request_until_there_is_no_token(table):
    table.query.side_effect = [
        {"Items": [USER_ITEM], "LastEvaluatedKey": {"PK": "a"}},
        {"Items": [POST_ITEM]},
    ]

    pages = list(
        DynamoCollection(User, Post).query_pages({"user_id": "u1"}, table=table)
    )

    # The second request resumes from the first page's token
    assert table.query.call_args_list[1].kwargs["ExclusiveStartKey"] == {"PK": "a"}
    assert [len(page[User]) for page in pages] == [1, 0]
    assert [len(page[Post]) for page in pages] == [0, 1]
    assert [page.token for page in pages] == [{"PK": "a"}, None]


def test_query_pages_checks_its_arguments_before_being_iterated(table):
    with pytest.raises(TypeError, match="post_id"):
        DynamoCollection(User, Post).query_pages(
            {"user_id": "u1", "post_id": "p1"}, table=table
        )
    table.query.assert_not_called()


def test_query_matches_partition_keys_built_from_different_attributes(table):
    models = DynamoCollection(User, Account)

    with pytest.raises(MissingAttributeError, match="missing attribute owner_id"):
        models.query({"user_id": "u1"}, table=table)
    with pytest.raises(ValueError, match="different partition keys"):
        models.query({"user_id": "u1", "owner_id": "u2"}, table=table)

    models.query({"user_id": "u1", "owner_id": "u1"}, table=table)
    assert table.query.called


def test_query_only_takes_partition_key_values(table):
    models = DynamoCollection(User, Post)

    with pytest.raises(TypeError, match="not: post_id"):
        models.query({"user_id": "u1", "post_id": "p1"}, table=table)
    with pytest.raises(ValueError, match="plain values"):
        models.query({"user_id": GreaterThanOrEqual("u1")}, table=table)


def test_query_needs_every_model_to_have_the_index(table):
    with pytest.raises(ValueError, match="Post.Meta has no index named 'GSI1'"):
        DynamoCollection(User, Post).query({"name": "Ann"}, "GSI1", table=table)


def test_query_uses_the_models_shared_default_table(table):
    class Base(DynamoModel):
        """A base model for the default table, so other tests' models are unaffected."""

        id: str

        class Meta:
            indexes = single_table_indexes(base=("BASE#{id}", "BASE"))

    class Profile(Base):
        """A profile inheriting the default table."""

        user_id: str

        # Each model declares its own Meta; ty reports redeclaring it in a subclass
        class Meta:  # ty: ignore[invalid-attribute-override]
            indexes = single_table_indexes(base=("USER#{user_id}", "PROFILE"))

    class Note(Base):
        """A note inheriting the default table."""

        user_id: str
        note_id: str

        # Each model declares its own Meta; ty reports redeclaring it in a subclass
        class Meta:  # ty: ignore[invalid-attribute-override]
            indexes = single_table_indexes(base=("USER#{user_id}", "NOTE#{note_id}"))

    Base.default_table(table)
    DynamoCollection(Profile, Note).query({"user_id": "u1"})
    assert table.query.called

    Note.default_table(Mock())
    with pytest.raises(ValueError, match="different default tables"):
        DynamoCollection(Profile, Note).query({"user_id": "u1"})


def test_a_rejected_query_is_a_value_error(table):
    rejection = botocore.exceptions.ClientError(
        {"Error": {"Code": "ValidationException", "Message": "bad request"}}, "Query"
    )
    table.query.side_effect = rejection
    collection = DynamoCollection(User, Post)

    with pytest.raises(ValueError, match="ValidationException bad request") as raised:
        collection.query({"user_id": "u1"}, table=table)
    assert raised.value.__cause__ is rejection

    # The pages form raises the same error once iterated
    with pytest.raises(ValueError, match="ValidationException bad request"):
        next(collection.query_pages({"user_id": "u1"}, table=table))
