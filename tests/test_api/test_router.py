"""Tests for registering resolvers and dispatching events with `pynamo.api`."""

from typing import Any

import pydantic
import pytest

from pynamo.api import (
    AppSyncEvent,
    ArgumentError,
    CognitoUser,
    ForbiddenError,
    NotCognitoUserError,
    ResolverNotFoundError,
    Router,
    SchemaError,
)
from pynamo.models import Page


class Post(pydantic.BaseModel):
    content: str


class User(pydantic.BaseModel):
    user_id: str
    name: str
    age: int

    @property
    def posts(self) -> list[Post]:
        """The user's posts."""
        return [Post(content=f"by {self.name}")]


_USERS = {"u1": User(user_id="u1", name="Ada", age=36)}


def _event(
    parent: str,
    field: str,
    arguments: dict[str, Any],
    selection: list[str],
    identity: Any = None,
) -> AppSyncEvent:
    """Create an AppSync event for a field, with the given arguments and selection."""
    return {
        "arguments": arguments,
        "identity": identity,
        "source": None,
        "request": {"headers": {}},
        "info": {
            "parentTypeName": parent,
            "fieldName": field,
            "variables": {},
            "selectionSetList": selection,
            "selectionSetGraphQL": "",
        },
        "prev": None,
        "stash": {},
    }


@pytest.fixture
def router() -> Router:
    """A router resembling the docs example, over an in-memory store."""
    router = Router()

    @router.query()
    def get_user(user_id: str) -> User:
        """Get a user by ID."""
        return _USERS[user_id]

    @router.query()
    def get_users(older_than: int | None, token: dict | None = None) -> Page[User]:
        users = [u for u in _USERS.values() if older_than is None or u.age > older_than]
        return Page(items=users, token=None)

    @router.mutation(deprecation_reason="Use renameUser")
    def update_user(user_id: str, name: str | None = None) -> User:
        user = _USERS[user_id].model_copy()
        if name is not None:
            user.name = name
        return user

    @router.query()
    def whoami(event: AppSyncEvent) -> str:
        identity: Any = event["identity"]
        return identity["username"]

    @router.query()
    def my_pool(user: CognitoUser) -> str:
        return f"{user.username} in {user.user_pool_id} ({user.region})"

    return router


# Registration


def test_decorators_return_the_function():
    router = Router()

    def ping() -> str:
        return "pong"

    assert router.query()(ping) is ping
    assert ping() == "pong"


def test_names_descriptions_and_deprecation(router):
    sdl = router.sdl()

    assert '"""Get a user by ID."""\n  getUser(userId: String!): User!' in sdl
    assert "getUsers(olderThan: Int, token: AWSJSON): UserPage!" in sdl
    assert (
        'updateUser(userId: String!, name: String): User! @deprecated(reason: "Use renameUser")'
        in sdl
    )
    # The event parameter isn't an argument
    assert "whoami: String!" in sdl


def test_explicit_names_and_no_converter():
    router = Router(name_converter=None)

    @router.query("fetchUser", description="Fetch one.")
    def get_user(user_id: str) -> User:
        raise NotImplementedError

    sdl = router.sdl()
    assert '"""Fetch one."""\n  fetchUser(user_id: String!): User!' in sdl
    assert "user_id: String!" in sdl


def test_duplicate_names_are_rejected():
    router = Router()

    @router.query()
    def get_user() -> str:
        raise NotImplementedError

    with pytest.raises(SchemaError, match="'getUser' on Query"):
        router.query("getUser")(get_user)


def test_async_resolvers_are_rejected():
    router = Router()

    async def get_user() -> str:
        raise NotImplementedError

    with pytest.raises(SchemaError, match="must not be async"):
        router.query()(get_user)


def test_schema_is_rebuilt_after_registering(router):
    first = router.schema()
    assert router.schema() is first

    @router.query()
    def ping() -> str:
        return "pong"

    assert router.schema() is not first
    assert "ping: String!" in router.sdl()


# Including routers


def test_included_resolvers_are_merged(router):
    posts = Router()

    @posts.query()
    def get_post() -> Post:
        return Post(content="hello")

    router.include_router(posts)

    assert "getPost: Post!" in router.sdl()
    assert router(_event("Query", "getPost", {}, ["content"])) == {"content": "hello"}


def test_included_names_must_not_clash(router):
    other = Router()

    @other.query()
    def get_user() -> str:
        raise NotImplementedError

    with pytest.raises(SchemaError, match="'getUser'"):
        router.include_router(other)


def test_included_name_converters_must_match(router):
    with pytest.raises(SchemaError, match="same name converter"):
        router.include_router(Router(name_converter=None))


# Dispatching events


def test_query_with_nested_selection(router):
    result = router(
        _event(
            "Query",
            "getUser",
            {"userId": "u1"},
            ["userId", "name", "posts", "posts/content"],
        ),
        None,
    )

    assert result == {"userId": "u1", "name": "Ada", "posts": [{"content": "by Ada"}]}


def test_page_result(router):
    result = router(
        _event("Query", "getUsers", {"olderThan": 40}, ["items", "items/name"])
    )

    assert result == {"items": []}


def test_mutation_with_default(router):
    renamed = router(
        _event("Mutation", "updateUser", {"userId": "u1", "name": "Bo"}, ["name"])
    )
    unchanged = router(_event("Mutation", "updateUser", {"userId": "u1"}, ["name"]))

    assert renamed == {"name": "Bo"}
    assert unchanged == {"name": "Ada"}


def test_event_is_passed_to_its_parameter(router):
    result = router(_event("Query", "whoami", {}, [], identity={"username": "ada"}))

    assert result == "ada"


def _cognito_identity(groups: list[str] | None = None) -> dict[str, Any]:
    """Create the identity of a Cognito user pool caller in the given groups."""
    return {
        "sub": "s1",
        "issuer": "https://cognito-idp.eu-west-2.amazonaws.com/eu-west-2_Pool",
        "username": "ada",
        "claims": {},
        "sourceIp": [],
        "defaultAuthStrategy": "ALLOW",
        "groups": groups,
    }


def test_cognito_user_is_passed_to_its_parameter(router):
    result = router(_event("Query", "myPool", {}, [], identity=_cognito_identity()))

    assert result == "ada in eu-west-2_Pool (eu-west-2)"


def test_cognito_user_requires_a_cognito_caller(router):
    with pytest.raises(NotCognitoUserError):
        router(_event("Query", "myPool", {}, [], identity=None))


def test_unknown_field(router):
    with pytest.raises(ResolverNotFoundError, match="Query.missing"):
        router(_event("Query", "missing", {}, []))


def test_fields_of_other_types_are_not_resolved(router):
    with pytest.raises(ResolverNotFoundError):
        router(_event("User", "getUser", {"userId": "u1"}, []))


def test_invalid_arguments(router):
    with pytest.raises(ArgumentError, match="'userId' is required"):
        router(_event("Query", "getUser", {}, ["name"]))


# Groups


def _group_router(enforce_groups: bool = True) -> Router:
    """A router with a mutation limited to the admins and owners groups."""
    router = Router(enforce_groups=enforce_groups)

    @router.mutation(groups=["admins", "owners"])
    def reset() -> bool:
        return True

    return router


@pytest.mark.parametrize("groups", [["admins"], ["owners", "staff"]])
def test_members_of_any_group_may_call(groups):
    event = _event("Mutation", "reset", {}, [], identity=_cognito_identity(groups))

    assert _group_router()(event) is True


@pytest.mark.parametrize("groups", [None, ["staff"]])
def test_non_members_are_forbidden(groups):
    event = _event("Mutation", "reset", {}, [], identity=_cognito_identity(groups))

    with pytest.raises(
        ForbiddenError, match="Mutation.reset is only for members of admins, owners"
    ):
        _group_router()(event)


def test_groups_require_a_cognito_caller():
    with pytest.raises(NotCognitoUserError):
        _group_router()(_event("Mutation", "reset", {}, [], identity=None))


def test_groups_are_not_checked_when_not_enforced():
    event = _event("Mutation", "reset", {}, [], identity=None)

    assert _group_router(enforce_groups=False)(event) is True


def test_included_resolvers_are_checked_by_the_including_router():
    router = Router()
    router.include_router(_group_router(enforce_groups=False))

    with pytest.raises(NotCognitoUserError):
        router(_event("Mutation", "reset", {}, [], identity=None))


@pytest.mark.parametrize(
    ("groups", "message"),
    [("admins", "collection of names"), ([], "at least one group")],
)
def test_invalid_groups_are_rejected(groups, message):
    with pytest.raises(SchemaError, match=message):
        Router().query(groups=groups)


@pytest.mark.parametrize(
    ("options", "directive"),
    [
        ({}, '@aws_auth(cognito_groups: ["admins", "owners"])'),
        (
            {"multi_auth": True},
            '@aws_cognito_user_pools(cognito_groups: ["admins", "owners"])',
        ),
    ],
)
def test_sdl_prints_the_group_directive(options, directive):
    router = Router(**options)

    @router.query(groups=["owners", "admins"])
    def reset() -> bool:
        return True

    assert f"reset: Boolean! {directive}" in router.sdl()


def test_sdl_group_directives_can_be_turned_off():
    router = Router(multi_auth=True)

    @router.query(groups=["admins"])
    def reset() -> bool:
        return True

    assert "@aws" not in router.sdl(include_group_directives=False)
