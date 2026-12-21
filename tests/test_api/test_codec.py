"""Tests for decoding arguments and encoding results in `pynamo.api`."""

import datetime
import decimal
import enum
import traceback

import pydantic
import pytest
from pydantic.alias_generators import to_camel

from pynamo.api import ArgumentError, SchemaError
from pynamo.api.codec import decode_arguments, encode_result
from pynamo.api.resolvers import Resolver
from pynamo.api.schema import PublishedTypes
from pynamo.models import Page
from pynamo.types import UUID

_TYPES = PublishedTypes(to_camel)
"""Every field published, with camelCase names."""


class Colour(enum.Enum):
    RED = "red"
    GREEN = "green"


class Address(pydantic.BaseModel):
    street_name: str


class Profile(pydantic.BaseModel):
    # The alias is the stored attribute name, which GraphQL doesn't use
    user_id: str = pydantic.Field(alias="PK")
    colour: Colour
    address: Address
    born: datetime.datetime
    score: decimal.Decimal
    extra: dict | None = None


class Post(pydantic.BaseModel):
    content: str


class User(pydantic.BaseModel):
    user_id: str
    colour: Colour
    score: decimal.Decimal
    data: dict
    created: datetime.datetime
    post_count: int = 0

    @property
    def posts(self) -> list[Post]:
        """Counts its calls, to show unselected properties aren't read."""
        self.post_count += 1
        return [Post(content="first"), Post(content="second")]


def find_users(
    user_id: str,
    older_than: int | None,
    limit: int = 10,
    name: str | None = "anyone",
) -> list[User]:
    """A resolver whose arguments cover each way an argument can be left out."""
    raise NotImplementedError


def save_profile(profile: Profile, colours: list[Colour]) -> Profile:
    """A resolver taking an input object and a list of enums."""
    raise NotImplementedError


_FIND_USERS = Resolver(find_users, "Query", "findUsers")
_SAVE_PROFILE = Resolver(save_profile, "Mutation", "saveProfile")


@pytest.fixture
def user() -> User:
    """A user with values of each encoded kind."""
    return User(
        user_id="u1",
        colour=Colour.GREEN,
        score=decimal.Decimal("1.5"),
        data={"count": decimal.Decimal(3), "ratio": decimal.Decimal("0.25")},
        created=datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC),
    )


# Decoding arguments


def test_omitted_arguments_take_defaults_or_none():
    kwargs = decode_arguments(_FIND_USERS, {"userId": "u1"}, _TYPES)

    # Defaults are left to Python; nullable arguments without one become None
    assert kwargs == {"user_id": "u1", "older_than": None}


def test_null_takes_the_default_only_if_none_isnt_accepted():
    kwargs = decode_arguments(
        _FIND_USERS,
        {"userId": "u1", "olderThan": 30, "limit": None, "name": None},
        _TYPES,
    )

    assert kwargs == {"user_id": "u1", "older_than": 30, "name": None}


def test_required_arguments_must_be_given():
    with pytest.raises(ArgumentError, match="'userId' is required"):
        decode_arguments(_FIND_USERS, {}, _TYPES)


def test_unknown_arguments_are_rejected():
    with pytest.raises(ArgumentError, match="Unknown argument.*user_id"):
        decode_arguments(_FIND_USERS, {"user_id": "u1"}, _TYPES)


def test_input_objects_are_renamed_decoded_and_validated():
    kwargs = decode_arguments(
        _SAVE_PROFILE,
        {
            "profile": {
                "userId": "u1",
                "colour": "RED",
                "address": {"streetName": "High Street"},
                "born": "2000-01-02T03:04:05Z",
                "score": 1.25,
                "extra": '{"a": [1, 2]}',
            },
            "colours": ["GREEN", "RED"],
        },
        _TYPES,
    )

    profile = kwargs["profile"]
    assert profile.user_id == "u1"
    assert profile.colour is Colour.RED
    assert profile.address.street_name == "High Street"
    assert profile.born == datetime.datetime(2000, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)
    assert profile.score == decimal.Decimal("1.25")
    assert profile.extra == {"a": [1, 2]}
    assert kwargs["colours"] == [Colour.GREEN, Colour.RED]


def test_enum_values_are_member_names():
    def paint(colours: list[Colour]) -> str:
        raise NotImplementedError

    with pytest.raises(
        ArgumentError, match="Argument 'colours': .* a member of Colour"
    ):
        decode_arguments(
            Resolver(paint, "Mutation", "paint"), {"colours": ["red"]}, _TYPES
        )


def test_validation_errors_name_the_argument():
    with pytest.raises(ArgumentError, match="Argument 'olderThan'"):
        decode_arguments(_FIND_USERS, {"userId": "u1", "olderThan": "old"}, _TYPES)


_VALID_PROFILE = {
    "userId": "u1",
    "colour": "RED",
    "address": {"streetName": "High Street"},
    "born": "2000-01-02T03:04:05Z",
    "score": 1,
}


@pytest.mark.parametrize(
    "profile, reason",
    [
        ("ann@private.example", "expected an object, got str"),
        ({"colour": "ann@private.example"}, "member of Colour"),
        ({"address": "ann@private.example"}, "expected an object, got str"),
        ({"address": {"streetName": ["ann@private.example"]}}, "address.street_name: "),
        ({"score": "ann@private.example"}, "score: Input should be a valid decimal"),
        ({"extra": "ann@private.example"}, "invalid JSON"),
    ],
)
def test_invalid_arguments_are_explained_without_quoting_them(profile, reason):
    if isinstance(profile, dict):
        profile = _VALID_PROFILE | profile

    with pytest.raises(ArgumentError) as raised:
        decode_arguments(_SAVE_PROFILE, {"profile": profile, "colours": []}, _TYPES)

    # The client is told what's wrong, and where
    assert "Argument 'profile'" in str(raised.value)
    assert reason in str(raised.value)

    # Lambda logs the traceback of an uncaught error, so it can't hold the value
    logged = "".join(traceback.format_exception(raised.value))
    assert "ann@private.example" not in logged


def test_invalid_list_arguments_are_not_quoted():
    arguments = {"profile": _VALID_PROFILE, "colours": "ann@private.example"}
    with pytest.raises(ArgumentError, match="expected a list, got str"):
        decode_arguments(_SAVE_PROFILE, arguments, _TYPES)


# Encoding results


def test_only_selected_fields_are_read(user):
    result = encode_result(user, User, ["userId", "__typename"], _TYPES)

    assert result == {"userId": "u1"}
    assert user.post_count == 0


def test_properties_and_nested_selections(user):
    result = encode_result(
        [user], list[User], ["userId", "posts", "posts/content"], _TYPES
    )

    assert result == [
        {"userId": "u1", "posts": [{"content": "first"}, {"content": "second"}]}
    ]
    assert user.post_count == 1


def test_scalars_are_json(user):
    result = encode_result(user, User, ["colour", "score", "data", "created"], _TYPES)

    assert result == {
        "colour": "GREEN",
        "score": 1.5,
        "data": {"count": 3, "ratio": 0.25},
        "created": "2026-01-02T03:04:05+00:00",
    }


def test_pages_publish_items_and_token(user):
    page = Page[User](items=[user], token={"PK": "USER#u1"})

    result = encode_result(page, Page[User], ["items", "items/userId", "token"], _TYPES)

    assert result == {"items": [{"userId": "u1"}], "token": {"PK": "USER#u1"}}


def test_none_is_kept():
    assert encode_result(None, User | None, ["userId"], _TYPES) is None


def test_wrong_model_type_is_rejected():
    with pytest.raises(TypeError, match="Expected User, got Post"):
        encode_result(Post(content="x"), User, ["userId"], _TYPES)


# Mappings of models


class Album(pydantic.BaseModel):
    posts: dict[UUID, Post] = {}
    by_colour: dict[Colour, Post | None] = {}
    counts: dict[str, int] = {}


def test_mappings_of_models_are_encoded_as_entries():
    album = Album(
        posts={
            "5f0c7a52-6d0f-4c55-9d5c-6f1f0a3f4b02": Post(content="first"),
            "0b9a2f64-1e0d-4b7e-8f55-2f7f3f1c9a01": Post(content="second"),
        },
        by_colour={Colour.RED: None, Colour.GREEN: Post(content="green")},
    )

    selection = ["posts", "posts/key", "posts/value", "posts/value/content"]
    selection += ["byColour", "byColour/key", "byColour/value/content"]
    # The mapping's own order is kept, and enum keys are member names
    assert encode_result(album, Album, selection, _TYPES) == {
        "posts": [
            {"key": key, "value": {"content": post.content}}
            for key, post in album.posts.items()
        ],
        "byColour": [
            {"key": "RED", "value": None},
            {"key": "GREEN", "value": {"content": "green"}},
        ],
    }


def test_only_the_selected_parts_of_entries_are_read(user):
    users = {"u1": user}

    keys = encode_result(users, dict[str, User], ["key", "__typename"], _TYPES)
    names = encode_result(
        users, dict[str, User], ["value", "value/userId", "value/__typename"], _TYPES
    )

    assert keys == [{"key": "u1"}]
    assert names == [{"value": {"userId": "u1"}}]
    assert user.post_count == 0


def test_plain_dicts_stay_json():
    album = Album(counts={"a": 1})
    assert encode_result(album, Album, ["counts"], _TYPES) == {"counts": {"a": 1}}


@pytest.mark.parametrize("annotation", [dict[str, Post], dict[str, list[Post]]])
def test_mappings_of_models_are_not_accepted(annotation):
    def save(posts: annotation) -> str:
        raise NotImplementedError

    with pytest.raises(SchemaError, match="can't be used as an input"):
        decode_arguments(
            Resolver(save, "Mutation", "save"), {"posts": {"a": {}}}, _TYPES
        )
