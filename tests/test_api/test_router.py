"""Tests for registering resolvers and dispatching events with `pynamo.api`."""

from typing import Any

import pydantic
import pytest

from pynamo.api import (
    AppSyncEvent,
    ArgumentError,
    Caller,
    Cognito,
    CognitoUser,
    ForbiddenError,
    GraphQLApiError,
    Iam,
    IamCaller,
    NotCognitoUserError,
    NotIamCallerError,
    ResolverNotFoundError,
    Router,
    SchemaError,
    UnsupportedCallerError,
    UserPoolNotAllowedError,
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


def _cognito_identity(
    groups: list[str] | None = None, pool_id: str = "eu-west-2_Pool"
) -> dict[str, Any]:
    """Create the identity of a Cognito user pool caller in the given groups."""
    return {
        "sub": "s1",
        "issuer": f"https://cognito-idp.eu-west-2.amazonaws.com/{pool_id}",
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


# Authorisation

_POOLS = {"staff": "eu-west-2_Staff", "client": "eu-west-2_Client"}

_IAM_IDENTITY = {
    "accountId": "123",
    "cognitoIdentityPoolId": None,
    "cognitoIdentityId": None,
    "sourceIp": [],
    "username": "session",
    "userArn": "arn:aws:sts::123:assumed-role/backend/session",
    "cognitoIdentityAuthType": None,
    "cognitoIdentityAuthProvider": None,
}


def _staff(*groups: str) -> dict[str, Any]:
    """Create the identity of a staff pool user in the given groups."""
    return _cognito_identity(list(groups), "eu-west-2_Staff")


def _client(*groups: str) -> dict[str, Any]:
    """Create the identity of a client pool user in the given groups."""
    return _cognito_identity(list(groups), "eu-west-2_Client")


def _call(router: Router, field: str, identity: Any, parent: str = "Query") -> Any:
    """Resolve a field with no arguments for a caller."""
    return router(_event(parent, field, {}, [], identity=identity))


def _ping(router: Router, name: str = "ping", **options: Any) -> None:
    """Register a query returning "pong" on the router."""

    def ping() -> str:
        return "pong"

    router.query(name, **options)(ping)


@pytest.fixture
def auth_router() -> Router:
    """A router whose fields are for staff, client owners, and backend services."""
    router = Router(user_pools=_POOLS, multi_auth=True)
    _ping(router, "staffOnly", auth=[Cognito(pools=["staff"])])
    _ping(
        router,
        "sites",
        auth=[Cognito(pools=["staff"]), Cognito(pools=["client"], groups=["Owner"])],
    )
    _ping(router, "backend", auth=[Iam()])
    return router


@pytest.mark.parametrize(
    ("field", "identity"),
    [
        ("staffOnly", _staff()),
        ("sites", _staff()),
        ("sites", _client("Owner")),
        ("backend", _IAM_IDENTITY),
    ],
)
def test_allowed_callers_reach_the_resolver(auth_router, field, identity):
    assert _call(auth_router, field, identity) == "pong"


@pytest.mark.parametrize(
    ("field", "identity", "error"),
    [
        ("staffOnly", _client("Owner"), UserPoolNotAllowedError),
        ("sites", _client("SystemAdministrator"), ForbiddenError),
        ("sites", _IAM_IDENTITY, ForbiddenError),
        ("backend", _staff(), ForbiddenError),
        ("sites", None, ForbiddenError),
    ],
)
def test_other_callers_are_refused(auth_router, field, identity, error):
    with pytest.raises(error):
        _call(auth_router, field, identity)


def test_auth_is_not_checked_when_not_enforced():
    router = Router(user_pools=_POOLS, enforce_auth=False)
    _ping(router, auth=[Cognito(pools=["staff"])])

    assert _call(router, "ping", None) == "pong"


def test_default_auth_applies_to_fields_without_their_own():
    router = Router(user_pools=_POOLS, default_auth=[Cognito(pools=["staff"])])
    _ping(router)
    _ping(router, "open", auth=[Cognito()])

    assert _call(router, "open", _client()) == "pong"
    with pytest.raises(UserPoolNotAllowedError):
        _call(router, "ping", _client())


def test_included_routers_without_a_default_take_the_parents():
    child = Router()
    _ping(child)
    parent = Router(user_pools=_POOLS, default_auth=[Cognito(pools=["staff"])])
    parent.include_router(child)

    assert _call(parent, "ping", _staff()) == "pong"
    with pytest.raises(UserPoolNotAllowedError):
        _call(parent, "ping", _client())


def test_included_routers_keep_their_own_default_and_fields_their_own_auth():
    child = Router(default_auth=[Cognito(pools=["client"])])
    _ping(child)
    _ping(child, "backend", auth=[Iam()])
    parent = Router(user_pools=_POOLS, default_auth=[Cognito(pools=["staff"])])
    parent.include_router(child)

    assert _call(parent, "ping", _client()) == "pong"
    assert _call(parent, "backend", _IAM_IDENTITY) == "pong"
    with pytest.raises(UserPoolNotAllowedError):
        _call(parent, "ping", _staff())


def test_defaults_carry_through_several_levels_of_inclusion():
    grandchild = Router()
    _ping(grandchild)
    child = Router()
    child.include_router(grandchild)
    parent = Router(user_pools=_POOLS, default_auth=[Cognito(pools=["client"])])
    parent.include_router(child)

    assert _call(parent, "ping", _client()) == "pong"
    with pytest.raises(UserPoolNotAllowedError):
        _call(parent, "ping", _staff())


def test_staff_and_client_routers_joined_under_one_parent():
    staff = Router(default_auth=[Cognito(pools=["staff"])])
    _ping(staff, "staffPing")
    client = Router(default_auth=[Cognito(pools=["client"], groups=["Owner"])])
    _ping(client, "clientPing")
    parent = Router(user_pools=_POOLS, multi_auth=True)
    parent.include_router(staff)
    parent.include_router(client)

    assert _call(parent, "staffPing", _staff()) == "pong"
    assert _call(parent, "clientPing", _client("Owner")) == "pong"
    with pytest.raises(UserPoolNotAllowedError):
        _call(parent, "staffPing", _client("Owner"))
    sdl = parent.sdl()
    assert "staffPing: String! @aws_cognito_user_pools\n" in sdl
    assert (
        'clientPing: String! @aws_cognito_user_pools(cognito_groups: ["Owner"])' in sdl
    )


def test_unknown_pool_names_are_rejected():
    router = Router(user_pools={"staff": "eu-west-2_Staff"})
    _ping(router, auth=[Cognito(pools=["clients"])])

    with pytest.raises(SchemaError, match="no ID for: clients"):
        router.sdl()
    with pytest.raises(SchemaError, match="no ID for: clients"):
        _call(router, "ping", _staff())


@pytest.mark.parametrize(
    ("annotation", "identity", "expected"),
    [
        (Caller, _IAM_IDENTITY, IamCaller),
        (Caller, _staff(), CognitoUser),
        (IamCaller, _IAM_IDENTITY, IamCaller),
        (CognitoUser, _client(), CognitoUser),
    ],
)
def test_callers_are_passed_to_their_parameters(annotation, identity, expected):
    router = Router(user_pools=_POOLS)

    def whoami(caller) -> str:
        return type(caller).__name__

    whoami.__annotations__["caller"] = annotation
    router.query()(whoami)

    assert _call(router, "whoami", identity) == expected.__name__


@pytest.mark.parametrize(
    ("annotation", "identity", "error"),
    [
        (Caller, None, UnsupportedCallerError),
        (IamCaller, _staff(), NotIamCallerError),
        (CognitoUser, _IAM_IDENTITY, NotCognitoUserError),
    ],
)
def test_callers_of_the_wrong_kind_raise_typed_errors(annotation, identity, error):
    router = Router()

    def whoami(caller) -> str:
        raise NotImplementedError

    whoami.__annotations__["caller"] = annotation
    router.query()(whoami)

    with pytest.raises(error):
        _call(router, "whoami", identity)


def test_injected_users_are_named_by_pool():
    router = Router(user_pools=_POOLS)

    @router.query()
    def pool(user: CognitoUser) -> str:
        return str(user.pool)

    assert _call(router, "pool", _client()) == "client"


# Printing authorisation directives


def test_sdl_prints_every_modes_directive(auth_router):
    sdl = auth_router.sdl()

    assert "staffOnly: String! @aws_cognito_user_pools\n" in sdl
    assert "sites: String! @aws_cognito_user_pools\n" in sdl
    assert "backend: String! @aws_iam\n" in sdl


def test_sdl_directives_can_be_left_out(auth_router):
    assert "@aws" not in auth_router.sdl(include_auth_directives=False)


def test_multi_auth_fields_need_authorisation_modes():
    router = Router(multi_auth=True)
    _ping(router)

    with pytest.raises(SchemaError, match="Query.ping has no authorisation modes"):
        router.sdl()


def test_a_user_pool_alone_prints_aws_auth_for_groups():
    router = Router()
    _ping(router, "admin", auth=[Cognito(groups=["admins"])])
    _ping(router)

    sdl = router.sdl()
    assert 'admin: String! @aws_auth(cognito_groups: ["admins"])\n' in sdl
    assert "  ping: String!\n" in sdl


# Errors AppSync reports


class SiteClosedError(GraphQLApiError):
    """An app's own error, reported to clients by its class name."""


def test_resolver_errors_reach_the_lambda_runtime_unchanged():
    router = Router()

    @router.query()
    def site() -> str:
        raise SiteClosedError("The site is closed")

    # The runtime reports `type(error).__name__` as errorType and `str(error)` as errorMessage
    with pytest.raises(SiteClosedError) as raised:
        _call(router, "site", None)
    assert type(raised.value).__name__ == "SiteClosedError"
    assert str(raised.value) == "The site is closed"


def test_auth_errors_are_named_for_their_cause(auth_router):
    with pytest.raises(GraphQLApiError) as raised:
        _call(auth_router, "staffOnly", _client("Owner"))

    assert type(raised.value).__name__ == "UserPoolNotAllowedError"
    assert (
        str(raised.value)
        == "Query.staffOnly isn't available to users of the 'client' user pool"
    )
