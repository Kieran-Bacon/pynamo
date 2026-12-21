# GraphQL API

`pynamo.api` is how a pynamo application's data reaches clients. It serves pydantic models, including [`DynamoModel`s](models.md), through an AWS AppSync API, using one Lambda function as a direct resolver. Python functions are registered on a `Router`, which generates the API's schema from their signatures and resolves the events AppSync sends.

Resolvers only need to read and write models. Follow-on work, such as notifying other users or updating aggregates, can be left to [stream handlers](streams.md), which receive every change a mutation makes once it has been written.

It needs the `graphql` extra, which installs `graphql-core`:

```
pip install "aws-pynamo[graphql]"
```

## Registering resolvers

Decorate functions with `router.query()` or `router.mutation()` to make them fields of
`Query` or `Mutation`. Their parameters become the field's arguments and their return
annotation its type:

```python
from pynamo.api import Router

router = Router()


@router.query()
def get_user(user_id: str) -> User:
    """Get a user by ID."""
    return User.get({"user_id": user_id})


@router.mutation(deprecation_reason="Use renameUser")
def update_user(user_id: str, name: str | None = None) -> User: ...
```

This publishes:

```graphql
type Query {
  """Get a user by ID."""
  getUser(userId: String!): User!
}

type Mutation {
  updateUser(userId: String!, name: String): User! @deprecated(reason: "Use renameUser")
}
```

Each decorator takes:

- `name`: the field's name, by default the function's name converted to camelCase.
- `description`: by default the summary of the function's docstring (see
  [Descriptions](#descriptions)).
- `deprecation_reason`: marks the field deprecated.
- `auth`: the authorisation modes allowed to call the field (see
  [Authorisation](#authorisation)).

Decorators return the function unchanged, so it can still be called directly, e.g. in
tests. Resolvers must be plain functions; `async def` functions are rejected.

## Names

Field, argument and resolver names are converted from Python's snake_case to camelCase.
Pass a different `name_converter` to `Router` to change this, or `None` to keep Python
names. Type names stay the class names, and enum values stay the member names.

Field aliases aren't used. A `DynamoModel` field aliased to a stored attribute name is
published under its converted Python name.

## Types

| Python | GraphQL |
| --- | --- |
| `str`, `int`, `float`, `bool` | `String`, `Int`, `Float`, `Boolean` |
| `Decimal` | `Float` |
| `pynamo.types.Id`, `pynamo.types.UUID`, `pynamo.types.UUID1` to `UUID8` and their `...Default` variants | `ID` |
| `datetime`, `date`, `time` | `AWSDateTime`, `AWSDate`, `AWSTime` |
| `dict[K, Model]`, for a pydantic model | `[<Model>Entry!]`, a list of keys and values; results only (see [Mappings](#mappings)) |
| any other `dict`, `dict[K, V]` | `AWSJSON` |
| `list[T]`, `set[T]`, `frozenset[T]` | `[T]` |
| an `Enum` | an enum of its member names |
| a pydantic model | an object type, or an input type named `<Model>Input` when used as an argument |
| `Page[T]` | `<T>Page`, with `items` and `token` |
| `T \| None` | nullable `T`; everything else is non-null |

`Annotated` metadata and `type` aliases are looked through. Other types, including
unions of several types besides `None`, `Literal`, `tuple`, and generics other than
those above, raise `SchemaError`; GraphQL unions and interfaces aren't generated.
`Decimal` is published as `Float`, so clients see a double, which can lose precision.

Only the `pynamo.types` aliases in the table are published as `ID`. They're recognised
by the alias itself, so a plain `str`, or an alias of your own built on `str`, stays a
`String`. AppSync treats `ID` and `String` values the same way; the difference only
shows in the schema clients see.

`Page[User]` is published as `UserPage`, without its `errors`, which hold raw items and
pydantic errors. Other generic models are named the same way, their arguments followed
by their own name, and their arguments must be classes. A resolver annotated
`-> Page[User]` may return a plain `Page`, such as one `User.query` returns: the fields
published, and how they're encoded, come from the annotation, not the returned object.

A resolver annotated `-> User` must return a `User` or a subclass, not a dict. A
subclass's extra fields aren't published, because the schema follows the annotation.

A model's object type has its fields and its public properties that have a return
annotation. Unannotated properties, names starting with `_` and
`functools.cached_property`s are left out, and properties can't take GraphQL arguments,
so a field like `posts(limit: Int)` isn't possible. Properties are only read when a
request selects them, so a property can query related items:

```python
class User(DynamoModel):
    ...

    @property
    def posts(self) -> list[Post]:
        """The user's posts; only queried when a request selects them."""
        pages = Post.query_pages({"user_id": self.user_id})
        return [post for page in pages for post in page.items]
```

Input types only have the model's fields. To leave a field or property out of the API,
see [Hiding fields](#hiding-fields).

Only the properties a request selects are run, and each runs once per object, so a property that
queries DynamoDB in a list of `n` items makes `n` queries.

Values are converted for JSON: `Decimal` fields are returned as floats, and inside
`dict` (`AWSJSON`) values `Decimal`s are returned as integers when whole and floats
otherwise, as DynamoDB returns every number as a `Decimal`. Dates and times are returned
with `isoformat()`. AppSync requires an offset on `AWSDateTime`, so naive `datetime`s are
rejected; use aware datetimes, such as [`pynamo.types.Datetime`](types.md#datetime).

### Mappings

GraphQL has no type for a mapping with arbitrary keys, so a `dict` whose values are a pydantic model is published as a list of entries. Each has a `key`, of whichever type the dict's keys map to, and a `value`:

```python
class Competence(DynamoModel):
    ...
    evidence: dict[UUID, Evidence] = {}
```

```graphql
type Competence {
  evidence: [EvidenceEntry!]!
}

"""An entry of a mapping holding Evidence values."""
type EvidenceEntry {
  """The entry's key"""
  key: ID!
  """The entry's value"""
  value: Evidence!
}
```

Entries are in the dict's own order, and `dict[K, Model | None]` has a nullable `value`. This applies to fields, properties and what resolvers return. The names `key` and `value` don't go through the name converter.

The entry type is named after the model, and shared by every mapping of that model with the same key type. Mappings of one model with different key types would need two types of the same name, so raise `SchemaError`, as does a model of your own named `EvidenceEntry`.

Two uses raise `SchemaError`, because `AWSJSON` doesn't follow a model's published fields and would show or accept [hidden ones](#hiding-fields):

- A model nested any deeper in a dict's values, such as `dict[str, list[Evidence]]`.
- A dict holding models in an argument or an input type. Take a list of models instead.

Only the annotation is checked, so a model returned inside a plain `dict` or `dict[str, Any]` is still written out whole, hidden fields included.

## Hiding fields

`router.type` leaves fields out of the API, such as those only meant to be stored. Give it a model from elsewhere, or decorate one defined beside the router:

```python
router.type(Evidence, exclude=["file_key"])


@router.type(exclude=["internal_note"])
class Device(BaseModel):
    name: str
    internal_note: str = ""
```

Both return the class unchanged. `exclude` takes the Python names of fields or public annotated properties. They're left out of the model's object type and input type, are never read or returned even if a request names them, and raise `ArgumentError` if an argument includes them, as an unknown field does.

The setting covers every resolver of the router, as each GraphQL type is published once, but not other routers. It also covers the model's subclasses, which can hide more fields with a setting of their own. A setting on a subclass doesn't affect its base, so a resolver annotated with the base still publishes the base's fields.

A model used as an input type can't hide a required field, as clients could never create it. Building the schema raises `SchemaError` naming the field; give it a default, or take a separate model as the argument.

`SchemaError` is also raised, when the type is registered, if the class isn't a pydantic model, a name isn't a field or property the model publishes, `exclude` is a string rather than a collection of names, or the model is already registered on the router.

## Arguments

Arguments are converted to Python and validated with pydantic before the resolver is
called. Enum names become members, input objects become models, and `AWSJSON` text is
parsed. Invalid arguments raise `ArgumentError`, which names the argument and the field
in it, and says what's wrong. It never quotes the value sent, as Lambda logs the error. A
validator's own message is passed on, so avoid putting the value in it.

An argument is optional if its parameter has a default or accepts `None`:

- Left out, it takes the default, or `None` if there is no default.
- Given as `null`, it's `None` if the parameter accepts `None`, and otherwise takes the
  default. So for `limit: int = 10`, `null` and leaving `limit` out both give `10`.

Defaults aren't shown in the schema, so clients can't see what value a left out argument
takes, and an argument with a default is optional even if its type isn't nullable.

Input objects are renamed to Python field names and validated by name, so field aliases,
such as a `DynamoModel`'s stored attribute names, play no part in the API. Validation
uses pydantic's defaults, so lax conversions apply, e.g. `"1"` is accepted for an `int`.

## Descriptions

Descriptions in the schema come from Google-style docstrings. A model's or resolver's
summary, its prose before any section, describes the type or field. A model's
`Attributes:` entries describe its fields, including entries in its base classes'
docstrings, and a resolver's `Args:` entries describe its arguments. Other sections,
such as `Returns:` and `Raises:`, are left out.

```python
class Site(BaseModel):
    """A site, holding equipment.

    Attributes:
        name: The site's name, as shown to clients
    """

    name: str


@router.query()
def get_site(site_id: str) -> Site:
    """Get a site.

    Args:
        site_id: The site's ID

    Raises:
        KeyError: If there's no such site
    """
```

```graphql
type Query {
  """Get a site."""
  getSite(
    """The site's ID"""
    siteId: String!
  ): Site!
}

"""A site, holding equipment."""
type Site {
  """The site's name, as shown to clients"""
  name: String!
}
```

A field's own `pydantic.Field(description=...)` wins over its `Attributes:` entry, and a
decorator's `description` over the resolver's summary.

A section starts at a line of only a name and a colon, with entries indented beneath as
`name: text` or `name (type): text`. Docstrings in other styles, such as
reStructuredText `:param name:` fields or NumPy underlined sections, are published whole
as the summary. A summary line that is only a word and a colon starts a section, so it
and the lines after it are left out.

## The event

A parameter annotated `AppSyncEvent` is passed the event AppSync sent, rather than
being an argument. Use it to read the caller's `identity` or the request headers:

```python
@router.query()
def me(event: AppSyncEvent) -> User:
    identity = event["identity"]
    if identity is None or "sub" not in identity:
        raise PermissionError("Sign in to see your profile")
    return User.get({"user_id": identity["sub"]})
```

## Callers

A parameter annotated with one of these types is passed the caller, built from the
event's identity, rather than being an argument:

| Annotation | Passed | Otherwise raises |
|---|---|---|
| `CognitoUser` | A user signed in with a Cognito user pool | `NotCognitoUserError` |
| `IamCaller` | A caller signing requests with AWS IAM, such as a backend service | `NotIamCallerError` |
| `Caller` | Either of them; check which with `isinstance` | `UnsupportedCallerError` |

A `CognitoUser` has the user's `sub`, `username`, `groups` and token `claims`, the
`user_pool_id` and `region` of their pool, and the pool's `pool` name if the router was
given it in `user_pools` (see [Authorisation](#authorisation)). An `IamCaller` has the
`account_id`, `user_arn`, `username` and `source_ip` of the request, and the Cognito
identity pool details if its credentials came from one. A resolver may ask for the
event and a caller together.

A caller using an API key, OpenID Connect or a Lambda authoriser is neither: it's
refused by every `auth` mode, and raises `UnsupportedCallerError` for a `Caller`
parameter. A Cognito user's `groups` and `claims` come from their token, so they're as
of when it was issued, not fresh from the pool.

Each injected type, `AppSyncEvent`, `CognitoUser`, `IamCaller` and `Caller`, may be asked
for once; a second parameter of the same type raises `SchemaError`. The annotation must
be exactly one of these types, so `CognitoUser | None`, `CognitoUser | IamCaller` written out
rather than `Caller`, or an `Annotated` `CognitoUser`, is treated as a GraphQL argument,
and building the schema fails. A resolver serving callers who may not be signed in
should take the `AppSyncEvent` and check its `identity`.

```python
@router.query()
def whoami(caller: Caller) -> str:
    if isinstance(caller, CognitoUser):
        return f"{caller.username} of the {caller.pool} pool"
    return caller.user_arn
```

### Caller records

Router [middleware](#middleware) can attach the caller's own record, such as their row
in a `Staff` table, with `request.attach_record(record)`. A resolver asking for
`CognitoUser[Staff]` is passed the user carrying it as `user.record`, typed `Staff`, so
the record is read once per event however many checks and resolvers use it:

```python
@router.mutation()
def create_client(address: UKAddress, user: CognitoUser[Staff]) -> Client:
    staff = user.record  # read and checked by the middleware
    ...
```

Fields open to callers with different kinds of record name all of them, and branch on
the record's type:

```python
@router.query()
def devices(user: CognitoUser[Staff | ClientStaff]) -> list[Device]:
    match user.record:
        case Staff():
            ...
        case ClientStaff():
            ...
```

If no record was attached, or it isn't an instance of the type named, the resolver isn't
called and `CallerRecordError` is raised. The check is `isinstance` only, so the type
must be a class or a union of classes, and the record's contents aren't validated. A
plain `CognitoUser` isn't checked; its `record` is whatever was attached, or None.
`CognitoUser[Staff]` counts as a `CognitoUser`, so a resolver can't ask for both.

Only Cognito users carry a record: attaching one for another caller raises
`NotCognitoUserError`. Attaching another record replaces the first. Inside middleware,
read the record attached so far from `request.record`: `request.caller` doesn't carry
it, only the user passed to the resolver does.

### Devices

```python
@router.mutation()
def forget_other_devices(user: CognitoUser, keep: str) -> int:
    """Forget every device the user has signed in on except one."""
    others = [device for key, device in user.devices().items() if key != keep]
    for device in others:
        device.forget()
    return len(others)
```

`user.devices()` returns the devices the pool tracks for the user as a dict of
`CognitoDevice`s keyed by device key. To get one device without listing the rest, use
`user.device(key)`, which raises `DeviceNotFoundError` if Cognito finds no device with
that key for the user. Cognito reports a missing user pool the same way, so the error
also covers a `CognitoUser` built with a wrong pool ID; Cognito's own error, which says
what was missing, is kept as its `__cause__`. Each device has its `key`, `name`, `attributes`, `remembered` status and timestamps. A device can be
forgotten with `forget()`, or marked remembered or not with `set_remembered()`. Device
tracking must be turned on for the user pool, or `devices()` returns nothing.

Without a `CognitoUser`, such as outside a resolver, use the classmethods
`CognitoDevice.get_all(user_pool_id, username)` and
`CognitoDevice.get(user_pool_id, username, key)`, which the user's methods call. A device
holds the `user_pool_id` and `username` it belongs to.

Devices are managed with Cognito's admin APIs, so the Lambda function needs the `cognito-idp:AdminListDevices`,
`cognito-idp:AdminGetDevice`, `cognito-idp:AdminForgetDevice` and `cognito-idp:AdminUpdateDeviceStatus` permissions on
the pool. Access is therefore controlled by the function's IAM role rather than the
caller's token: a resolver can act on any user's devices if it builds a `CognitoUser`
itself.

## Authorisation

Each field lists the authorisation modes allowed to call it with `auth`, any one of
which is enough:

- `Cognito(pools=..., groups=..., exclude_groups=...)` allows users of the named user
  pools, or of every pool if none are named. If it names groups, the user must be in at
  least one of them. If it names `exclude_groups`, a user in any of them is refused, even
  if they're also in an allowed group.
- `Iam()` allows callers signing their requests with AWS IAM.

Pools are named in the router's `user_pools`, which maps each name to the pool's ID. The
app reads the IDs from its configuration; only the router used as the Lambda handler
needs them. Every pool named in `auth` or `default_auth` must be one of its names, or
building the schema, and the first event, raise `SchemaError`. The IDs aren't checked
against Cognito: a wrong ID makes that pool's users unknown, so modes naming the pool
refuse them with `UserPoolNotAllowedError`, while modes naming no pools still allow them.

```python
router = Router(
    user_pools={
        "staff": os.environ["STAFF_USER_POOL_ID"],
        "client": os.environ["CLIENT_USER_POOL_ID"],
    },
    multi_auth=True,
)


@router.query(auth=[
    Cognito(pools=["staff"]),
    Cognito(pools=["client"], groups=["Owner"]),
    Iam(),
])
def get_site(site_id: str) -> Site: ...
```

Here any staff user may call `getSite`, but only client users in the `Owner` group, and
backend services over IAM. Groups are checked against the caller's token, so removing a
user from a group takes effect only when their token expires, an hour by default.

`exclude_groups` suits user pools shared by different kinds of user. For example,
`Cognito(groups=["Staff"], exclude_groups=["Client"])` refuses a staff user who is also
in the `Client` group. AppSync's directives can't refuse a group, so excluded groups are
only checked in the Lambda function (see [Checks in the Lambda
function](#checks-in-the-lambda-function)).

Requiring several groups at once needs a check in the resolver or in
[middleware](#middleware). See [examples/auth.py](https://github.com/Kieran-Bacon/pynamo/blob/develop/examples/auth.py) for a runnable
example.

### Default modes

A field without `auth` takes its router's `default_auth`. Routers included in another
pass their `default_auth` to their fields that don't list their own, and fields of
routers without one take the including router's. This lets an API's fields be split by
who calls them:

```python
staff = Router(default_auth=[Cognito(pools=["staff"])])
client = Router(default_auth=[Cognito(pools=["client"], groups=["Owner"])])

router = Router(user_pools={...}, multi_auth=True)
router.include_router(staff)
router.include_router(client)
```

### Checks in the Lambda function

Before decoding the arguments, the router checks the caller against the field's modes:

- A user of a pool no `Cognito` mode allows raises `UserPoolNotAllowedError`. AppSync's
  group directives match group names in any user pool, so this check is what stops a
  client `Owner` calling a field meant for staff `Owner`s.
- A user refused only because they're in an excluded group raises `ForbiddenError`
  naming the excluded groups they're in.
- Any other caller the modes don't allow raises `ForbiddenError`, which
  `UserPoolNotAllowedError` is a kind of.

The pool and excluded group checks are only made here, so turning the checks off with
`Router(enforce_auth=False)` leaves them unchecked. A refused caller still costs a
Lambda invocation.

### Directives in the schema

`router.sdl()` prints the AppSync directive for each mode on each field, so AppSync
refuses callers of other modes and groups before invoking the function:

```graphql
getSite(siteId: String!): Site! @aws_cognito_user_pools @aws_iam
```

AppSync can't limit groups per pool, so a field's `cognito_groups` are those of all its
`Cognito` modes together, and are only printed when every one of them names groups.
`exclude_groups` are never printed.

Create the router with `multi_auth=True` when the API has authorisation modes besides
its Cognito user pool, which must be the default mode. Then:

- Every field's directives are written out in full, including the default mode's, so
  no field relies on AppSync's fallback to the default mode. A field without `auth` or a
  `default_auth` raises `SchemaError` when the schema is built.
- Every object type a field returns, directly, in a list or nested in other types, is
  printed with the directives of every mode that can reach it. Groups aren't repeated
  on types, as the field's own directive already limits who reaches them.

```graphql
type Site @aws_cognito_user_pools @aws_iam {
  ...
}
```

Without `multi_auth`, the API is taken to be authorised by a Cognito user pool alone.
Only fields limited to groups get a directive, `@aws_auth(cognito_groups: [...])`, and
`Iam` raises `SchemaError`.

The router can't see the API's configuration, so `multi_auth` must match it. AppSync
doesn't allow `@aws_auth` on APIs with several modes, and only enforces
`@aws_cognito_user_pools` and `@aws_iam` on APIs with several modes; its docs don't say
whether the wrong setting is rejected or silently unenforced. Input types, enums and
scalars get no directives, as AppSync doesn't authorise them. A type reached by several
fields gets every one of their modes, so its fields are readable by any of them wherever
it's returned.

`router.sdl(include_auth_directives=False)` prints no directives. With only that or
`enforce_auth=False`, the other still applies; with both, every field is open to callers
of the default mode, which can help while testing an API. Neither warns, and directives
only take effect once the printed schema is deployed.

## Middleware

Middleware are checks run before every resolver of a router, such as refusing callers
whose record is missing or deactivated. Each is a function given the `Request`, which
has the `event` and the `caller`, and refuses the call by raising. They run in the order
listed:

```python
class MixedGroupsError(GraphQLApiError):
    """The caller's token holds both staff and client groups."""


def refuse_mixed_groups(request: Request) -> None:
    """Refuse tokens holding both staff and client groups."""
    user = request.require_cognito_user()
    if STAFF_GROUPS & set(user.groups) and CLIENT_GROUPS & set(user.groups):
        raise MixedGroupsError("The token holds both staff and client groups")


def load_caller(request: Request) -> None:
    """Attach the caller's active Staff or ClientStaff record."""
    user = request.require_cognito_user()
    request.attach_record(read_active_record(user))


router = Router(multi_auth=True, middleware=[refuse_mixed_groups, load_caller])
```

A field may list its own with `middleware=`, which replaces the router's rather than
adding to it, or turn them off with `middleware=[]`:

```python
@router.query(middleware=[refuse_mixed_groups])
def health() -> str: ...


@router.query(middleware=[])
def version() -> str: ...
```

Routers included in another pass their `middleware` to their fields that don't list
their own, and fields of routers without any take the including router's, as with
[default modes](#default-modes).

For each event the router checks the caller's [authorisation](#authorisation), decodes
the arguments, runs the middleware, and then calls the resolver, so a malformed request
raises `ArgumentError` before middleware reads anything. Middleware is given only the
`Request`, not the decoded arguments. It runs whether or not `enforce_auth` is on, and
isn't involved in building the schema or the resolver manifest. Like resolvers, it must
be synchronous; `async def` functions raise `SchemaError` when registered. Raise a `GraphQLApiError` subclass to refuse a call, so AppSync reports the
reason by its class name, as with the authorisation errors.

## Combining routers

Routers can be split across modules and combined with `include_router`, which copies
the other router's resolvers and [type settings](#hiding-fields). Names must not clash, and both routers must use the same
name converter. Fields without their own `auth` take the included router's
`default_auth`, or this router's if it has none, and likewise for `middleware`.

```python
router = Router()
router.include_router(users.router)
router.include_router(posts.router)
```

`include_router` copies the resolvers registered at the time it's called, so later
registrations on the other router aren't included. An included router's `default_auth`
and `middleware` are fixed onto its fields without their own at that point too, so
changing either router's afterwards doesn't change fields already included, and the
lists of nested routers are never merged. Fields of routers without a default keep none,
so they take the default of whichever router finally handles the events. `enforce_auth`
and `multi_auth` always come from the router that handles the event or prints the
schema.

Type settings apply to every resolver of the combined router, not only the included ones, and both routers having settings for the same model raises `SchemaError`. If several routers return a model, register it on one of them or on the router that includes them.

## Deploying

`router.sdl()` returns the schema to deploy the AppSync API with. It leaves out
AppSync's own scalars, which AppSync doesn't allow a schema to declare. Annotations are
resolved when first used, so they can reference classes defined later, but that also
means an unsupported one is only reported when the schema is built or the resolver is
first called. Building the schema checks every resolver, so calling `sdl()` in a test
catches mistakes before they reach a request.

Use the router as the Lambda handler, and attach the function as a direct Lambda
resolver to each `Query` and `Mutation` field:

```python
def lambda_handler(event, context):
    return router(event, context)
```

Only `Query` and `Mutation` fields are resolved: other fields are read from what those
resolvers return, so attach the function to root fields only.
Subscriptions and AppSync's batch invoke (`BatchInvoke`) aren't supported.

### Generating the deployment files

`router.resolver_manifest()` lists the fields to attach the Lambda function to, as
`{"type": "Query", "field": "getSite"}` entries sorted by type and field. The
`pynamo-appsync` command, also run as `python -m pynamo.api.generate`, writes it and
the schema into a directory, for tools such as Terraform to deploy:

```
pynamo-appsync appsync_api.app:router --out infra/appsync
```

This writes `schema.graphql` and `resolvers.json`. The router is imported from the
working directory by its `module:attribute` path, which runs the module's top-level
code, so the module must import without the API's runtime configuration, such as
environment variables that only exist when deployed; read those with defaults, or after
import. Only user pool names, not IDs, matter to the schema, so placeholder IDs are
enough in CI. Types and fields follow the order resolvers are registered in, so the
files only change when the code does.

In CI, `--check` writes nothing and exits with status 1 if either file is out of date,
naming each one. The files are generated the same way on every run and compared
ignoring line endings, so only a real change fails the check.
`--no-auth-directives` leaves the directives out, as `sdl(include_auth_directives=False)`
does. A router that can't be imported or published exits with status 2.

## Errors

- `SchemaError`: a resolver or type can't be published, e.g. an unsupported type, a
  missing return annotation or an unknown name in `exclude`. Raised when registering or
  building the schema.
- `ResolverNotFoundError`: an event names a field with no resolver.
- `ArgumentError`: an event's arguments are missing or invalid.
- `ForbiddenError`: the caller isn't allowed by any of the field's authorisation modes.
- `UserPoolNotAllowedError`: a `ForbiddenError` for a Cognito user whose pool the field
  doesn't allow.
- `UnsupportedError`: the caller asked for an action that can't be performed. It's the
  base class for errors that name a specific reason, such as `UnsupportedCallerError`.
  Subclass it for the app's own unsupported actions.
- `NotCognitoUserError`, `NotIamCallerError` and `UnsupportedCallerError`: a resolver
  asks for a `CognitoUser`, `IamCaller` or `Caller`, and the caller isn't one.
- `CallerRecordError`: a resolver asks for a `CognitoUser[Staff]`, and middleware
  attached no record, or one that isn't a `Staff`.

The authorisation and caller errors are also `PermissionError`s.

Exceptions raised by resolvers, middleware or the router's checks aren't caught. The Lambda
runtime reports them with the exception's class name as the `errorType` and its message
as the `errorMessage`, and AppSync passes both to the client. Subclass `GraphQLApiError`
for the app's own errors, so their names describe the failure.
