"""Tests for registering resolvers and dispatching events with `pynamo.api`."""

from typing import Any

import pydantic
import pytest

from pynamo.api import (
    AppSyncEvent,
    ArgumentError,
    Caller,
    CallerRecordError,
    Cognito,
    CognitoUser,
    ForbiddenError,
    GraphQLApiError,
    Iam,
    IamCaller,
    Middleware,
    NotCognitoUserError,
    NotIamCallerError,
    Request,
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


def test_included_type_settings_are_copied(router):
    files = _evidence_router()
    router.include_router(files)

    # Settings apply to the whole router, and later ones aren't included
    files.type(Post, exclude=["content"])
    assert "fileKey" not in router.sdl()
    assert "content: String!" in router.sdl()
    event = _event("Query", "getEvidence", {}, ["filename", "fileKey"])
    assert router(event) == {"filename": "a.pdf"}


def test_included_type_settings_must_not_clash(router):
    router.type(Evidence, exclude=["filename"])

    with pytest.raises(SchemaError, match="Evidence is already registered"):
        router.include_router(_evidence_router())


# Type settings


class Evidence(pydantic.BaseModel):
    """A file, whose storage key is internal."""

    filename: str
    file_key: str = ""

    @property
    def location(self) -> str:
        """Fails, to show it's never read once hidden."""
        raise AssertionError("read a hidden property")


def _evidence_router() -> Router:
    """Create a router hiding where evidence is stored, returning and taking it."""
    router = Router()
    router.type(Evidence, exclude=["file_key", "location"])

    @router.query()
    def get_evidence() -> Evidence:
        return Evidence(filename="a.pdf", file_key="secret")

    @router.query()
    def list_evidence() -> Page[Evidence]:
        return Page(items=[get_evidence()])

    @router.mutation()
    def save_evidence(evidence: Evidence) -> str:
        return evidence.file_key

    return router


def test_type_returns_the_class_from_both_forms():
    router = Router()

    @router.type(exclude=["internal_note"])
    class Device(pydantic.BaseModel):
        name: str
        internal_note: str
        owner: Owner  # Defined later, so the model is incomplete when registered

    class Owner(pydantic.BaseModel):
        name: str

    @router.query()
    def device() -> Device:
        raise NotImplementedError

    Device.model_rebuild(_types_namespace={"Owner": Owner})
    assert isinstance(Device, type)
    assert router.type(Evidence, exclude=["file_key"]) is Evidence
    assert "type Device {\n  name: String!\n  owner: Owner!\n}" in router.sdl()


def test_excluded_fields_are_left_out_of_every_type():
    sdl = _evidence_router().sdl()

    assert "type Evidence {\n  filename: String!\n}" in sdl
    assert "input EvidenceInput {\n  filename: String!\n}" in sdl
    assert "items: [Evidence!]!" in sdl


def test_excluded_fields_are_never_returned():
    router = _evidence_router()
    names = ["filename", "fileKey", "location"]

    assert router(_event("Query", "getEvidence", {}, names)) == {"filename": "a.pdf"}
    selection = ["items", *(f"items/{name}" for name in names)]
    assert router(_event("Query", "listEvidence", {}, selection)) == {
        "items": [{"filename": "a.pdf"}]
    }


def test_excluded_fields_are_not_accepted():
    router = _evidence_router()
    evidence = {"filename": "a.pdf"}
    event = _event("Mutation", "saveEvidence", {"evidence": evidence}, [])
    assert router(event) == ""

    evidence["fileKey"] = "chosen"
    with pytest.raises(ArgumentError, match="Evidence has no field 'fileKey'"):
        router(event)


def test_exclusions_apply_to_subclasses_with_their_own():
    class Photo(Evidence):
        width: int
        camera: str

    router = _evidence_router()
    router.type(Photo, exclude=["camera"])

    @router.query()
    def photo() -> Photo:
        raise NotImplementedError

    assert "type Photo {\n  filename: String!\n  width: Int!\n}" in router.sdl()


def test_settings_belong_to_one_router():
    hidden = _evidence_router()
    shown = Router()

    @shown.query()
    def get_evidence() -> Evidence:
        return Evidence(filename="a.pdf", file_key="k")

    event = _event("Query", "getEvidence", {}, ["filename", "fileKey"])
    assert hidden(event) == {"filename": "a.pdf"}
    assert shown(event) == {"filename": "a.pdf", "fileKey": "k"}


def test_registering_a_type_drops_what_was_cached():
    router = Router()

    @router.query()
    def get_evidence() -> Evidence:
        return Evidence(filename="a.pdf", file_key="k")

    event = _event("Query", "getEvidence", {}, ["filename", "fileKey"])
    assert "fileKey" in router(event)
    assert "fileKey" in router.sdl()

    router.type(Evidence, exclude=["file_key"])
    assert "fileKey" not in router(event)
    assert "fileKey" not in router.sdl()


@pytest.mark.parametrize(
    "model, exclude, message",
    [
        (Evidence, ["fileKey"], "Evidence publishes no field or property named"),
        (Page[Evidence], ["errors"], "publishes no field or property named 'errors'"),
        (Evidence, "file_key", "not a string"),
        (dict, ["file_key"], "only pydantic models"),
        ("Evidence", ["file_key"], "only pydantic models"),
    ],
)
def test_invalid_type_settings_are_rejected(model, exclude, message):
    with pytest.raises(SchemaError, match=message):
        Router().type(model, exclude=exclude)
    with pytest.raises(SchemaError, match=message):
        Router().type(exclude=exclude)(model)


def test_a_type_is_only_registered_once():
    router = _evidence_router()
    with pytest.raises(SchemaError, match="Evidence is already registered"):
        router.type(Evidence, exclude=["filename"])


def test_required_fields_of_inputs_cannot_be_excluded():
    router = Router()
    router.type(Post, exclude=["content"])

    @router.query()
    def save(posts: list[Post]) -> str:
        raise NotImplementedError

    with pytest.raises(SchemaError, match="Post.content is required but excluded"):
        router.sdl()


def test_exclusions_apply_within_mappings():
    router = _evidence_router()

    @router.query()
    def evidence_by_id() -> dict[str, Evidence]:
        return {"e1": Evidence(filename="a.pdf", file_key="secret")}

    selection = ["key", "value", "value/filename", "value/fileKey"]
    assert "evidenceById: [EvidenceEntry!]!" in router.sdl()
    assert router(_event("Query", "evidenceById", {}, selection)) == [
        {"key": "e1", "value": {"filename": "a.pdf"}}
    ]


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


def test_excluded_groups_are_refused_in_the_lambda_but_not_printed():
    router = Router(user_pools=_POOLS, multi_auth=True)
    _ping(router, auth=[Cognito(groups=["A"], exclude_groups=["B"])])

    # The Lambda function refuses the excluded group, naming it
    assert _call(router, "ping", _client("A")) == "pong"
    with pytest.raises(ForbiddenError, match="members of B"):
        _call(router, "ping", _client("A", "B"))

    # AppSync can't refuse a group, so the directive lists only the allowed ones
    assert 'ping: String! @aws_cognito_user_pools(cognito_groups: ["A"])\n' in (
        router.sdl()
    )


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


# Middleware


class Staff(pydantic.BaseModel):
    name: str


class ClientStaff(pydantic.BaseModel):
    company: str


class MixedTokenError(GraphQLApiError):
    """A caller's token holds both staff and client groups."""


def _recorder(calls: list[str], name: str) -> Middleware:
    """Create middleware noting its name in `calls` each time it runs."""

    def record(request: Request) -> None:
        calls.append(name)

    return record


def _load(record: object, calls: list[str] | None = None) -> Middleware:
    """Create middleware attaching `record` to the caller, noting each load."""

    def load(request: Request) -> None:
        if calls is not None:
            calls.append("load")
        request.attach_record(record)

    return load


def test_middleware_runs_in_order_before_the_resolver():
    calls: list[str] = []
    router = Router(middleware=[_recorder(calls, "first"), _recorder(calls, "second")])

    @router.query()
    def ping() -> str:
        calls.append("resolver")
        return "pong"

    assert _call(router, "ping", None) == "pong"
    assert calls == ["first", "second", "resolver"]


def test_middleware_runs_after_auth():
    calls: list[str] = []
    router = Router(user_pools=_POOLS, middleware=[_recorder(calls, "check")])
    _ping(router, auth=[Cognito(pools=["staff"])])

    with pytest.raises(UserPoolNotAllowedError):
        _call(router, "ping", _client())
    assert calls == []


def test_middleware_runs_after_arguments_are_decoded(router):
    calls: list[str] = []
    router.middleware = (_recorder(calls, "check"),)

    with pytest.raises(ArgumentError):
        router(_event("Query", "getUser", {}, ["name"]))
    assert calls == []


def test_middleware_refuses_calls_by_raising():
    calls: list[str] = []

    def refuse_mixed_tokens(request: Request) -> None:
        raise MixedTokenError("The token holds staff and client groups")

    router = Router(middleware=[refuse_mixed_tokens, _recorder(calls, "after")])

    @router.query()
    def ping() -> str:
        calls.append("resolver")
        return "pong"

    with pytest.raises(MixedTokenError, match="staff and client"):
        _call(router, "ping", _staff())
    assert calls == []


def test_fields_override_or_opt_out_of_the_routers_middleware():
    calls: list[str] = []
    router = Router(middleware=[_recorder(calls, "router")])
    _ping(router, "inherits")
    _ping(router, "overrides", middleware=[_recorder(calls, "field")])
    _ping(router, "optsOut", middleware=[])

    for field in ("inherits", "overrides", "optsOut"):
        _call(router, field, None)
    assert calls == ["router", "field"]


def test_included_routers_pass_their_middleware_down():
    calls: list[str] = []
    child = Router(middleware=[_recorder(calls, "child")])
    _ping(child, "childField")
    _ping(child, "ownField", middleware=[_recorder(calls, "own")])
    bare = Router()
    _ping(bare, "bareField")
    parent = Router(middleware=[_recorder(calls, "parent")])
    parent.include_router(child)
    parent.include_router(bare)

    for field in ("childField", "ownField", "bareField"):
        _call(parent, field, None)
    assert calls == ["child", "own", "parent"]


def test_middleware_carries_through_several_levels_of_inclusion():
    calls: list[str] = []
    grandchild = Router()
    _ping(grandchild)
    child = Router(middleware=[_recorder(calls, "child")])
    child.include_router(grandchild)
    parent = Router(middleware=[_recorder(calls, "parent")])
    parent.include_router(child)

    _call(parent, "ping", None)
    assert calls == ["child"]


def test_records_reach_the_resolver_read_once():
    calls: list[str] = []
    router = Router(middleware=[_load(Staff(name="Ada"), calls)])

    @router.query()
    def me(user: CognitoUser[Staff]) -> str:
        return user.record.name

    assert _call(router, "me", _staff()) == "Ada"
    assert calls == ["load"]


@pytest.mark.parametrize(
    ("record", "expected"),
    [(Staff(name="Ada"), "staff Ada"), (ClientStaff(company="Acme"), "client of Acme")],
)
def test_records_of_several_types_are_branched_on(record, expected):
    router = Router(middleware=[_load(record)])

    @router.query()
    def me(user: CognitoUser[Staff | ClientStaff]) -> str:
        match user.record:
            case Staff(name=name):
                return f"staff {name}"
            case ClientStaff(company=company):
                return f"client of {company}"

    assert _call(router, "me", _staff()) == expected


def test_missing_records_fail_clearly():
    router = Router()

    @router.query()
    def me(user: CognitoUser[Staff]) -> str:
        return user.record.name

    with pytest.raises(
        CallerRecordError, match="type Staff, but the middleware attached none"
    ):
        _call(router, "me", _staff())


def test_records_of_the_wrong_type_fail_clearly():
    router = Router(middleware=[_load(ClientStaff(company="Acme"))])

    @router.query()
    def me(user: CognitoUser[Staff]) -> str:
        return user.record.name

    with pytest.raises(
        CallerRecordError, match="type Staff, but the middleware attached ClientStaff"
    ):
        _call(router, "me", _staff())


def test_plain_cognito_users_need_no_record():
    router = Router()

    @router.query()
    def me(user: CognitoUser) -> str:
        return user.username

    assert _call(router, "me", _staff()) == "ada"


def test_middleware_leaves_the_schema_and_manifest_unchanged():
    def build(middleware: list[Middleware] | None) -> Router:
        router = Router(middleware=middleware)

        @router.query(middleware=[] if middleware else None)
        def me(user: CognitoUser[Staff]) -> str:
            return user.record.name

        return router

    plain, checked = build(None), build([_load(Staff(name="Ada"))])
    assert checked.sdl() == plain.sdl()
    assert checked.resolver_manifest() == plain.resolver_manifest()


async def _async_check(request: Request) -> None:
    """Middleware that can't be run, as it's a coroutine function."""


@pytest.mark.parametrize("middleware", [[_async_check], ["not callable"]])
def test_middleware_must_be_synchronous_callables(middleware):
    with pytest.raises(SchemaError, match="middleware|Middleware"):
        Router(middleware=middleware)
    with pytest.raises(SchemaError, match="middleware|Middleware"):
        Router().query(middleware=middleware)
