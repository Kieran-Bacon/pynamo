"""Tests for building the AppSync schema from resolvers in `pynamo.api`."""

import datetime
import decimal
import enum
import textwrap
from typing import Annotated, Any

import pydantic
import pytest
import typing_extensions
from pydantic.alias_generators import to_camel

from pynamo.api import AppSyncEvent, Cognito, Iam, SchemaError
from pynamo.api.auth import FieldAuth
from pynamo.api.resolvers import Resolver
from pynamo.api.schema import PublishedTypes, build_schema, print_sdl
from pynamo.models import DynamoModel, Page, single_table_indexes
from pynamo.types import (
    UUID,
    UUID4,
    UUID5,
    UUID7,
    Datetime,
    Email,
    Id,
    UKAddress,
    UUID4Default,
    UUID7Default,
    UUIDDefault,
)

_TYPES = PublishedTypes(to_camel)
"""Every field published, with camelCase names."""


class Post(DynamoModel):
    """A user's post."""

    user_id: str
    post_id: str
    content: str

    class Meta:
        indexes = single_table_indexes(base=("USER#{user_id}", "POST#{post_id}"))


class User(DynamoModel):
    class Meta:
        indexes = single_table_indexes(base=("USER#{user_id}", "USER"))

    user_id: str
    name: str = pydantic.Field(description="Display name")
    age: int

    @property
    def posts(self) -> list[Post]:
        """The user's posts."""
        return []

    @property
    def internal(self):
        """Unannotated, so left out of the schema."""
        return None


class Colour(enum.Enum):
    """A colour."""

    RED = "red"
    GREEN = "green"


class Node(pydantic.BaseModel):
    """A model that references itself."""

    value: int
    children: list[Node] = []


def _sdl(*resolvers: Resolver) -> str:
    """Build a schema from resolvers with camelCase names and print it as SDL."""
    return print_sdl(build_schema(resolvers, _TYPES))


def test_docs_example():
    def get_user_info(user_id: str, event: AppSyncEvent) -> User:
        """Get a user."""
        raise NotImplementedError

    def get_users(
        user_id: str, older_than: int | None, continuation_token: dict | None = None
    ) -> Page[User]:
        raise NotImplementedError

    def update_user(user_id: str, name: str | None = None, age: int = 0) -> User:
        raise NotImplementedError

    sdl = _sdl(
        Resolver(get_user_info, "Query", "getUserInfo", "Get a user."),
        Resolver(get_users, "Query", "getUsers"),
        Resolver(update_user, "Mutation", "updateUser", None, "Use editUser"),
    )

    assert sdl == (
        textwrap.dedent('''\
            type Query {
              """Get a user."""
              getUserInfo(userId: String!): User!
              getUsers(userId: String!, olderThan: Int, continuationToken: AWSJSON): UserPage!
            }

            type User {
              userId: String!
              """Display name"""
              name: String!
              age: Int!
              """The user's posts."""
              posts: [Post!]!
            }

            """A user's post."""
            type Post {
              userId: String!
              postId: String!
              content: String!
            }

            type UserPage {
              """The models returned by the request"""
              items: [User!]!
              """
              Pass as `start_token` to continue the query; None when there are no more
              """
              token: AWSJSON
            }

            type Mutation {
              updateUser(userId: String!, name: String, age: Int): User! @deprecated(reason: "Use editUser")
            }''')
    )


def test_scalars_enums_and_recursive_models():
    class Reading(pydantic.BaseModel):
        at: datetime.datetime
        on: datetime.date
        amount: decimal.Decimal
        data: dict[str, int]
        tags: set[str]
        colour: Colour | None

    def reading(colour: Colour) -> Reading:
        raise NotImplementedError

    def tree() -> Node:
        raise NotImplementedError

    sdl = _sdl(Resolver(reading, "Query", "reading"), Resolver(tree, "Query", "tree"))

    # AppSync's own scalars are used but not declared
    assert "scalar AWS" not in sdl
    assert "at: AWSDateTime!" in sdl
    assert "on: AWSDate!" in sdl
    assert "amount: Float!" in sdl
    assert "data: AWSJSON!" in sdl
    assert "tags: [String!]!" in sdl
    # Enums are named after their members, and shared by inputs and outputs
    assert '"""A colour."""\nenum Colour {\n  RED\n  GREEN\n}' in sdl
    assert "colour: Colour\n" in sdl
    assert "reading(colour: Colour!): Reading!" in sdl
    assert "children: [Node!]!" in sdl


def test_shared_types_map_to_their_underlying_scalars():
    class Contact(pydantic.BaseModel):
        contact_id: UUID4
        seen: Datetime
        email: Email
        address: UKAddress | None = None

    def contact() -> Contact:
        raise NotImplementedError

    sdl = _sdl(Resolver(contact, "Query", "contact"))

    assert "contactId: ID!" in sdl
    assert "seen: AWSDateTime!" in sdl
    assert "email: String!" in sdl
    assert "address: UKAddress\n" in sdl


def test_identifier_types_map_to_id():
    class Account(pydantic.BaseModel):
        account_id: UUID4
        reference: Id
        parent_id: UUID4 | None = None
        aliases: list[Id] = []
        owner_id: UUID4Default
        group_id: UUID4Default | None = None
        member_ids: list[UUID4Default] = []
        any_id: UUID
        any_default_id: UUIDDefault
        named_id: UUID5 | None = None
        event_id: UUID7
        trace_ids: list[UUID7Default] = []
        name: str

    def account(account_id: UUID4, reference: Id | None = None) -> Account:
        raise NotImplementedError

    sdl = _sdl(Resolver(account, "Query", "account"))

    assert "accountId: ID!" in sdl
    assert "reference: ID!" in sdl
    assert "parentId: ID\n" in sdl
    assert "aliases: [ID!]!" in sdl
    assert "ownerId: ID!" in sdl
    assert "groupId: ID\n" in sdl
    assert "memberIds: [ID!]!" in sdl
    assert "anyId: ID!" in sdl
    assert "anyDefaultId: ID!" in sdl
    assert "namedId: ID\n" in sdl
    assert "eventId: ID!" in sdl
    assert "traceIds: [ID!]!" in sdl
    assert "name: String!" in sdl
    assert "account(accountId: ID!, reference: ID): Account!" in sdl


def test_model_arguments_become_input_types():
    class Address(pydantic.BaseModel):
        street_name: str

    class Profile(pydantic.BaseModel):
        address: Address

        @property
        def summary(self) -> str:
            return ""

    def save(profile: Profile) -> Profile:
        raise NotImplementedError

    sdl = _sdl(Resolver(save, "Mutation", "save"), Resolver(save, "Query", "q"))

    assert "input ProfileInput {\n  address: AddressInput!\n}" in sdl
    assert "input AddressInput {\n  streetName: String!\n}" in sdl
    # Properties are only on the output type
    assert "type Profile {\n  address: Address!\n  summary: String!\n}" in sdl
    assert "save(profile: ProfileInput!): Profile!" in sdl


def test_unsupported_field_names_its_path():
    class Holder(pydantic.BaseModel):
        value: int | str

    def holder() -> Holder:
        raise NotImplementedError

    with pytest.raises(SchemaError, match="Holder.value: union types aren't supported"):
        build_schema([Resolver(holder, "Query", "holder")], _TYPES)


def test_names_that_collide_are_rejected():
    class Clash(pydantic.BaseModel):
        user_id: str
        userId: str  # Deliberately collides with user_id once converted

    def clash() -> Clash:
        raise NotImplementedError

    with pytest.raises(SchemaError, match="more than one field named 'userId'"):
        build_schema([Resolver(clash, "Query", "clash")], _TYPES)


def test_a_query_is_required():
    def update() -> str:
        raise NotImplementedError

    with pytest.raises(SchemaError, match="at least one query"):
        build_schema([Resolver(update, "Mutation", "update")], _TYPES)


# Authorisation directives


class Site(pydantic.BaseModel):
    """A site, holding equipment."""

    name: str
    equipment: list[Equipment]


class Equipment(pydantic.BaseModel):
    """Equipment at a site, which may hold more equipment."""

    serial: str
    parts: list[Equipment] = []
    owner: Owner | None = None


class Owner(pydantic.BaseModel):
    """Who owns some equipment."""

    name: str


class SiteFilter(pydantic.BaseModel):
    """Which sites to list."""

    name: str


def _auth_schema():
    """Build a schema whose fields reach the same types by different modes."""

    def sites(where: SiteFilter) -> list[Site]:
        raise NotImplementedError

    def owner() -> Owner:
        raise NotImplementedError

    staff = FieldAuth((Cognito(pools=["staff"], groups=["Owner"]),))
    service = FieldAuth((Iam(),))
    return build_schema(
        [
            Resolver(sites, "Query", "sites", auth=staff),
            Resolver(owner, "Query", "owner", auth=service),
        ],
        _TYPES,
    )


def test_types_get_every_mode_reaching_them():
    sdl = print_sdl(_auth_schema(), multi_auth=True)

    # Reached through a list, a nested list and an optional field, by staff only
    assert "type Site @aws_cognito_user_pools {" in sdl
    assert "type Equipment @aws_cognito_user_pools {" in sdl
    # Also returned directly to IAM callers
    assert "type Owner @aws_cognito_user_pools @aws_iam {" in sdl
    # Input types and the root types get no directives
    assert "input SiteFilterInput {" in sdl
    assert "type Query {" in sdl


def test_fields_keep_their_groups():
    sdl = print_sdl(_auth_schema(), multi_auth=True)

    assert (
        'sites(where: SiteFilterInput!): [Site!]! @aws_cognito_user_pools(cognito_groups: ["Owner"])'
        in sdl
    )
    assert "owner: Owner! @aws_iam" in sdl


def test_types_get_no_directives_for_a_user_pool_alone():
    def sites() -> list[Site]:
        raise NotImplementedError

    auth = FieldAuth((Cognito(groups=["Owner"]),))
    sdl = print_sdl(
        build_schema([Resolver(sites, "Query", "sites", auth=auth)], _TYPES),
        multi_auth=False,
    )

    assert 'sites: [Site!]! @aws_auth(cognito_groups: ["Owner"])' in sdl
    assert "type Site {" in sdl


def test_directives_can_be_left_out():
    assert "@aws" not in print_sdl(_auth_schema())


def test_aws_scalars_are_left_out_of_the_printed_schema():
    def at() -> datetime.datetime:
        raise NotImplementedError

    sdl = print_sdl(build_schema([Resolver(at, "Query", "at")], _TYPES))

    assert sdl == "type Query {\n  at: AWSDateTime!\n}"


# Descriptions from docstrings


class Base(pydantic.BaseModel):
    """A base model.

    Attributes:
        name: The base's name
        size: The base's size
    """

    name: str
    size: int


class Derived(Base):
    """A derived model, redescribing one field.

    Attributes:
        size: The derived size
        colour: The colour
    """

    colour: str = pydantic.Field(description="Set on the field")
    plain: int = 0


def test_descriptions_come_from_docstring_sections():
    def derived(name: str, size: int = 0) -> Derived:
        """Get a derived model.

        Args:
            name: Which one to get

        Raises:
            KeyError: If there's none
        """
        raise NotImplementedError

    sdl = _sdl(Resolver(derived, "Query", "derived"))

    assert '"""Get a derived model."""\n  derived(\n' in sdl
    assert '"""Which one to get"""\n    name: String!\n    size: Int\n' in sdl
    assert "Raises" not in sdl
    assert '"""A derived model, redescribing one field."""\ntype Derived {' in sdl
    # Inherited entries, entries a subclass replaces, and a field's own description
    assert '"""The base\'s name"""\n  name: String!' in sdl
    assert '"""The derived size"""\n  size: Int!' in sdl
    assert '"""Set on the field"""\n  colour: String!' in sdl
    assert "  plain: Int!\n}" in sdl


def test_explicit_descriptions_win_over_docstrings():
    def ping() -> str:
        """From the docstring."""
        raise NotImplementedError

    sdl = _sdl(Resolver(ping, "Query", "ping", "Given explicitly"))

    assert '"""Given explicitly"""' in sdl
    assert "From the docstring" not in sdl


# Mappings of models


def _returning(annotation) -> Resolver:
    """Create a query returning a type, named after nothing in particular."""

    def query() -> annotation:
        raise NotImplementedError

    return Resolver(query, "Query", "query")


type Owners = dict[UUID, Owner]
type Tree = dict[str, Tree] | list[Tree] | int
type OwnerTree = dict[str, OwnerTree] | Owner
type Listed[T] = list[T]
# As older libraries declare aliases, whose class differs from the built-in one
Backported = typing_extensions.TypeAliasType("Backported", list[Owner])  # noqa: UP040


def test_mappings_of_models_become_lists_of_entries():
    class Fleet(pydantic.BaseModel):
        owners: Owners
        former: dict[UUID4, Owner] | None = None
        colours: dict[Colour, Node | None]

        @property
        def equipment(self) -> dict[str, Equipment]:
            """Equipment by serial."""
            return {}

    sdl = _sdl(_returning(Fleet))

    # Mappings with the same GraphQL types share an entry type
    assert "owners: [OwnerEntry!]!" in sdl
    assert "former: [OwnerEntry!]\n" in sdl
    assert "equipment: [EquipmentEntry!]!" in sdl
    assert (
        textwrap.dedent("""\
            type OwnerEntry {
              \"\"\"The entry's key\"\"\"
              key: ID!
              \"\"\"The entry's value\"\"\"
              value: Owner!
            }""")
        in sdl
    )
    assert "key: Colour!" in sdl
    assert "value: Node\n" in sdl


def test_resolvers_can_return_mappings():
    assert "query: [OwnerEntry!]!" in _sdl(_returning(dict[str, Owner]))


def test_mappings_with_different_keys_clash():
    class Fleet(pydantic.BaseModel):
        owners: dict[str, Owner]
        former: dict[UUID, Owner]

    with pytest.raises(
        SchemaError, match=r"dict\[ID!, Owner!\] and dict\[String!, Owner!\] both map"
    ):
        _sdl(_returning(Fleet))


def test_entry_names_clash_with_models():
    class OwnerEntry(pydantic.BaseModel):
        owners: dict[str, Owner]

    with pytest.raises(SchemaError, match="both map to the GraphQL type 'OwnerEntry'"):
        _sdl(_returning(OwnerEntry))


@pytest.mark.parametrize(
    "annotation",
    [
        dict[str, list[Owner]],
        dict[str, dict[str, Owner]],
        dict[str, list[Owner | None] | None],
        dict[str, Annotated[list[Owner], "metadata"]],
        dict[str, Owners],
        dict[str, Listed[Owner]],
        dict[str, Backported],
    ],
)
def test_models_cannot_be_nested_deeper_in_a_mapping(annotation):
    with pytest.raises(SchemaError, match="can't nest them any deeper"):
        _sdl(_returning(annotation))


def test_mappings_of_unions_holding_models_are_unsupported():
    for annotation in (dict[str, Owner | int], dict[str, OwnerTree]):
        with pytest.raises(SchemaError, match="union types aren't supported"):
            _sdl(_returning(annotation))


def test_mappings_of_models_cannot_be_inputs():
    class Fleet(pydantic.BaseModel):
        owners: dict[str, Owner]

    def direct(owners: dict[str, Owner]) -> str:
        raise NotImplementedError

    def nested(fleet: Fleet) -> str:
        raise NotImplementedError

    for resolver in (direct, nested):
        with pytest.raises(SchemaError, match="can't be used as an input"):
            _sdl(Resolver(resolver, "Query", "query"))


@pytest.mark.parametrize(
    "annotation",
    [
        dict,
        dict[str, Any],
        dict[str, int | str],
        dict[str, list[dict[str, int]]],
        dict[str, pydantic.JsonValue],
        dict[str, Tree],
    ],
)
def test_other_dicts_stay_json(annotation):
    assert _sdl(_returning(annotation)) == "type Query {\n  query: AWSJSON!\n}"


def test_entries_and_their_models_get_every_mode_reaching_them():
    resolver = _returning(dict[str, Site])
    schema = build_schema([resolver], _TYPES, FieldAuth((Cognito(), Iam())))
    sdl = print_sdl(schema, multi_auth=True)

    for name in ("SiteEntry", "Site", "Equipment", "Owner"):
        assert f"type {name} @aws_cognito_user_pools @aws_iam {{" in sdl
