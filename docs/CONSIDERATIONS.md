# Considerations

These are the limitations and quirks of each part of pynamo, worth knowing before relying on it.

## Models (`pynamo.models`)

### Every model declares its own `Meta`

A model's `Meta` must declare its own `indexes`, so a subclass of a model never silently reuses its parent's keys. Defining one without its own `Meta` raises `TypeError`. The checked settings are kept on the model as `_meta`, and the declared `Meta` is left as a plain class. Type checkers such as ty type a nested class as that exact class, so redeclaring `Meta` in a subclass of a model is reported as an invalid override. That needs a `# ty: ignore[invalid-attribute-override]` on the subclass's `Meta`. Subclassing `DynamoModel` itself isn't affected.

### The default table is inherited by class attribute lookup

`DynamoModel.default_table(table)` stores the table on the class it's called on, and
`Meta.table` does the same when the model is defined. Subclasses find it through normal
class attribute lookup, so the nearest class that set a default wins. It's one table per class for the whole process. If the table must
differ per request, pass it to each call or set the default at the start of each
request.

### `update` doesn't run model validators

`update` validates each value against a copy of the model that has only its fields and
field validators. Model validators (`@model_validator`) aren't run, because they need
the whole model and `update` has only the changed values. Field validators that read
other fields through `ValidationInfo.data` see no other fields. The item DynamoDB
returns is validated in full, but only after it has been written.

### `update` replaces lists, dicts and union-typed models whole

A mapping is a partial update only for a field whose type is a single pydantic model,
optionally `| None`. Lists, sets, dicts and fields typed as a union of several models
are replaced whole. To change part of a list, `get` the item, change it, and `put` it.
`put` diffs against the checkpoint and sends only the attributes that changed.

### Partial `update`s need the parent map to exist

`{"identity": {"username": "new"}}` sets `identity.username` in DynamoDB. If the stored
`identity` is missing or `null`, DynamoDB rejects the document path, and `update`
raises `ValueError`. Set the whole attribute with a model instance first.

### `update` can't rewrite index keys from partial or computed values

When an update changes an attribute a secondary index is built from, every key of that index is rewritten, not only the key the attribute is in. Secondary indexes are sparse, so the item may be missing the index's other keys. Every attribute of the index therefore needs a plain value: either one passed to `update` or a primary key value. The exception is a `None` value, which removes the index's keys without needing the others. An update that touches an index attribute raises `ValueError` before anything is sent in these cases:

- another attribute of that index isn't given;
- the attribute is given a nested mapping or an `Increment`.

A key built from a property is never rewritten, because `update` can't tell which fields the property reads. Changing those fields leaves the stored key with its old value, without an error. Use `put` for these changes.

### Secondary indexes are always sparse

A local or global secondary index built from an attribute that is `None` writes none of its keys, so the item is left out of the index. There's no option to write the `None` instead. Some consequences:

- Querying a secondary index with `None` for an attribute builds a key like `BUILDING#None`, which only matches items written before indexes were sparse. Those items keep their old keys until they're written again.
- A column key holding `None` is still dumped as `NULL`, which DynamoDB rejects for a key attribute. Use a template key for an optional attribute.
- The primary index isn't sparse, so a `None` there is still formatted into the key, e.g. `USER#None`.

### `Increment` isn't validated against the field

`Increment` checks that the amount is an `int` or `Decimal`, but DynamoDB computes the
result. The field's type and validators, such as `ge=0`, are only checked when the
returned item is validated, after the write.

### Keys without a template are the model's own fields

A key with no template, such as `PrimaryIndex(KeyPair("player_id"), KeyPair("points"))`, is the model field with the key's name. It's stored once, by the normal field dump, and keeps its type, so a number key is stored as a number. Some consequences:

- The field must be stored under its own name, so a field with a different alias can't be a key. Defining the model raises `ValueError` otherwise.
- Values passed to `get`, `remove`, `update` and `query` for the key are used as they are, without being validated as the field. A key that holds a number needs a number: `{"points": "5"}` won't match an item stored with `points=5`.
- `Equal`, `Between`, `BeginsWith`, `GreaterThan`, `GreaterThanOrEqual`, `LessThan` and `LessThanOrEqual` on a column sort key are applied to the key's value directly, so they compare it as its own type. The other comparators are filters.
- `scan` and `DynamoCollection` have no key prefix to match on, so a model whose primary keys are both column keys matches every item in its table.

### Datetimes in key templates are written in ISO 8601

A datetime filling a template field without a format spec, such as `{created}`, is written with `isoformat()`, e.g. `2026-01-02T03:04:05+00:00`, rather than `str()`'s space-separated form. A format spec (`{created:%Y-%m-%d}`) or conversion (`{created!s}`) opts out and uses standard `str.format` behaviour. Only `datetime.datetime` is affected: `str()` of a `date` is already ISO 8601. Timezone-aware and naive datetimes produce different text (`+00:00` or nothing), so mixing them in one key breaks its sort order and lookups. Column keys aren't templates, so a datetime column key is stored by the normal field dump.

### Floats and datetimes are converted when sent to DynamoDB

boto3 only accepts `int` and `Decimal` numbers and has no date or time type, so every value a model sends is converted first: written items (`put`, `update`), column key values (`get`, `remove`, `update`, `query`) and filter values and comparator operands (`query`, `scan`). Some consequences:

- A `float` is stored as the `Decimal` of its shortest text (`repr`), so `0.1` is stored as `0.1`. It's read back as a `float` by the field's validation. NaN and infinity are still rejected by boto3.
- `datetime`, `date` and `time` values are stored as `isoformat()` text, and DynamoDB compares them as text. Naive and aware datetimes, or datetimes with different offsets, don't sort or match as their moments in time would. Use `pynamo.types.Datetime` to store every value in UTC.
- Only what's sent is converted. `model_dump` still returns floats and datetimes.
- Key templates format the original value, so format specs such as `{created:%Y-%m-%d}` still apply. A comparator on a template key is formatted into the key text the same way.
- `Increment` still only takes an `int` or `Decimal`.

### Sort key ranges compare key text, not attribute values

A comparator on a sort key attribute becomes a range on the key text, e.g. `Between("2024-01", "2024-03")` on `date` in `ORDER#{date}#{order_id}` becomes `BETWEEN 'ORDER#2024-01#' AND 'ORDER#2024-03#\U0010ffff'`. Bounds include both ends, as DynamoDB's `BETWEEN` does. When the attribute isn't the last in the key, the range reaches every key that continues past a matching value, by appending the highest code point. One-sided ranges (`GreaterThan`, `LessThan`, ...) are capped by the key text before the attribute, here `ORDER#`, so they don't read other item types in the partition. Some consequences:

- Key text sorts by character, so values only compare as expected when they sort that way as text: zero-padded numbers and ISO dates do, `9` and `10` don't. Use a format spec, such as `{n:010d}`, for numbers.
- A value containing a character that sorts below the separator after it (e.g. `!` before `#`) can fall inside a range it doesn't match. No filter is added to remove it.
- `LessThan` ends just below the bound by lowering its last character and appending the highest code point, so a key continuing with that code point would be missed. Real keys don't contain it.
- A key that starts with an attribute, such as `{date}#...`, has no text to cap a one-sided range, so the range runs to the end of the partition.

### `query` and `scan` return one request's page

`query` and `scan` (and `DynamoCollection.query`) send a single DynamoDB request and return its page. DynamoDB applies `Limit` before filtering, and stops at 1 MB read, so a page can hold fewer items than `limit`, even none, while its `token` says there are more. Callers that need a full page or every item should follow the token, or use `query_pages` / `scan_pages`, which keep requesting until DynamoDB has no more. Filling a page to `limit` across requests was left out: it would need the token of an item part way through a response, which DynamoDB doesn't return.

`query_pages` and `scan_pages` check their arguments when called, but send each request only as the iterator reaches it, so a DynamoDB error is raised while iterating.

### `DynamoCollection` matches items to models by key prefix

A `DynamoCollection` decides which model an item is by the literal text at the start of each model's primary key templates. Models whose prefixes overlap, such as `POST#{post_id}` and `POST#DRAFT#{draft_id}`, can't be in the same collection, even when the full templates could tell the items apart. A model whose primary key templates both start with a field has no prefixes, so it overlaps every other model. A type attribute stored on each item would lift this limit, at the cost of changing what `put` writes and not working for items already stored.

### `DynamoCollection.query` only takes partition key values

Each model builds its own partition key from the query's values, and the keys must match. Models whose templates use different attribute names, such as `USER#{user_id}` and `USER#{owner_id}`, need a value for each name. Sort key conditions and filters aren't supported, as sort key templates and attributes differ between models. Filter the returned models in Python instead.

### `DynamoCollection` filters on the partition key prefix too

The item filter checks every model's partition and sort key prefixes, even though the key condition already fixes the partition key. The partition key prefix check is redundant, but it keeps the filter the same as the one each model's `scan` uses.

### Logs include primary keys and, at `DEBUG`, item contents

`INFO` records name the primary key of the item read or written, e.g. `Getting Order {'PK': 'CUSTOMER#c1', ...} from orders`, and `update` lists the names (not values) of the changed attributes. An invalid item returned by a model's `query` or `scan` is logged at `WARNING` by its primary key, table and the location and type of each validation failure, never its stored values. `DynamoCollection` queries still log whole invalid items and their validation errors at `DEBUG`, and stream `DEBUG` records include the validation error for each model that rejected a change, which quote the values. If keys or items hold sensitive data, keep the `pynamo` loggers above the level that would expose them.

## GraphQL API (`pynamo.api`)

### Only some Python types map to GraphQL

Unions of more than one type besides `None`, `Literal`, `tuple`, and generics other than
`list`, `set`, `frozenset` and `dict` raise `SchemaError`. GraphQL unions and interfaces
aren't generated. `Decimal` is published as `Float`, so clients see a double, which can
lose precision.

### Only `Id` and the UUID types are published as `ID`

Fields and arguments typed with `pynamo.types.Id`, `pynamo.types.UUID`, a versioned UUID type such as `pynamo.types.UUID4`, or one of their `...Default` variants appear as the `ID` scalar in the schema. Any other identifier, such as a plain `str`, stays a `String`. They're recognised by the alias itself, so an alias of your own built on `str` is a `String` even if it holds IDs. AppSync handles `ID` and `String` values the same way; the difference only shows in the schema clients see.

### Model properties are fields only when annotated

A model's public properties are output fields if they have a return annotation.
Unannotated properties, names starting with `_` and `functools.cached_property` are
left out. Properties can't take GraphQL arguments, so a field like `posts(limit: Int)`
isn't possible. Input types only have the model's fields.

### `Page` publishes only `items` and `token`

`Page[User]` is published as `UserPage`. Its `errors` aren't published, because they
hold raw items and pydantic errors. Other generic models are named in the same way,
with their arguments followed by their own name, and their arguments must be classes.

### Argument defaults aren't in the schema

An argument whose parameter has a default is optional in the schema, even if its type
isn't nullable, and the default isn't shown. Clients can't see what value an omitted
argument takes.

An omitted argument takes its parameter's default. Without a default, it's `None` if
the annotation accepts `None`, and an `ArgumentError` otherwise. An explicit `null`
is passed as `None` when the annotation accepts it, and otherwise takes the default.
So for `limit: int = 10`, `null` and omitting `limit` both give `10`.

### Arguments are validated by Python field name

Input objects are renamed to Python field names and validated with
`by_alias=False, by_name=True`. Field aliases, such as a `DynamoModel`'s stored
attribute names, play no part in the GraphQL API. Validation runs with pydantic's
defaults, so lax conversions apply, e.g. `"1"` is accepted for an `int`.

### Results must be the annotated models

A resolver annotated `-> User` must return a `User` (or a subclass), not a dict. A
subclass's extra fields aren't published, because the schema follows the annotation.

### Only selected fields are read

A result is encoded from AppSync's `selectionSetList`, so properties the request
didn't select never run. Every selected property does run, once per object, so a
property that queries DynamoDB in a list of `n` items makes `n` queries.

### Numbers and dates are converted for JSON

`Decimal` fields are returned as floats. Inside `dict` (`AWSJSON`) values, `Decimal`s
are returned as integers when whole and floats otherwise, as DynamoDB returns every
number as a `Decimal`. Dates and times are returned with `isoformat()`. AppSync requires
an offset on `AWSDateTime`, so naive `datetime`s are rejected; use aware datetimes.
`AWSJSON` arguments are parsed if they arrive as JSON text.

### Only field and argument names are converted

The router's name converter renames fields, arguments and resolvers. Type names stay
the class name, and enum values stay the member names, not the members' values.

### Only `Query` and `Mutation` fields are resolved

The router resolves events whose `parentTypeName` is `Query` or `Mutation`. Fields of
other types are resolved from the returned object, so attach the Lambda resolver to
root fields only. Subscriptions and AppSync's batch invoke (`BatchInvoke`) aren't
supported.

### Resolvers must be synchronous functions

Resolvers must be plain functions; `async def` functions raise `SchemaError` when
registered. Exceptions they raise are not caught. AppSync reports them to the client
with the exception's class name as the `errorType`, so those class names are part of
the API.

### Resolver mistakes surface when the schema is built

Annotations are resolved when first used, so they can reference classes defined later.
An unsupported annotation is only reported when the schema is built, or when the
resolver is first called. Call `router.sdl()` in a test or deploy step to catch these
before requests do.

### Each injected type can be asked for once

A resolver may have one parameter each of `AppSyncEvent`, `CognitoUser`, `IamCaller` and `Caller`. Two parameters of the same injected type raise `SchemaError`; `CognitoUser[Staff]` counts as a `CognitoUser`. Injected parameters are recognised by their exact annotation, so `CognitoUser | None`, `CognitoUser | IamCaller` written out (rather than `Caller`) or an `Annotated` `CognitoUser` is treated as a GraphQL argument, and building the schema fails. A resolver serving callers who may not be signed in should take the `AppSyncEvent` and check its `identity`.

### `CognitoUser` is recognised by its identity's keys

A caller is taken to be a Cognito user pool user when its identity has both an `issuer` and a `username`, which no other authorisation mode's identity has. The user pool ID is the last part of the issuer URL, and the region is the start of the pool ID. `groups` and `claims` come from the caller's token, so they're as of when the token was issued, not fresh from the pool.

### Devices are managed with Cognito's admin APIs

AppSync's `Authorization` header holds either the user's ID token or access token, depending on the client, and Cognito's own-device APIs need the access token. `CognitoUser` and `CognitoDevice` use the admin APIs instead, so the Lambda function needs `cognito-idp:AdminListDevices`, `cognito-idp:AdminForgetDevice` and `cognito-idp:AdminUpdateDeviceStatus` on the user pool. Pool access is therefore controlled by the function's IAM role rather than the caller's token: a resolver can act on any user's devices if it builds a `CognitoUser` itself. Device tracking must be turned on for the pool, or `devices()` returns nothing. One Cognito client is kept per region for the life of the Lambda process.

### Callers are recognised by their identity's keys

An identity with both an `issuer` and a `username` is a Cognito user, and one with an `accountId` and `userArn` an IAM caller; no other mode's identity has these. Any other caller, such as one using an API key, OpenID Connect or a Lambda authoriser, is neither: it's refused by every `auth` mode, and raises `UnsupportedCallerError` for a `Caller` parameter.

### Groups come from the caller's token

`Cognito(groups=...)` is checked against the groups in the caller's token, so removing a user from a group takes effect only when their token expires, an hour by default. A mode is satisfied by membership of any one of its groups; requiring several groups at once needs a check in the resolver.

### User pools are only told apart in the Lambda function

AppSync's `cognito_groups` match group names in any of the API's user pools, and a field has a single `@aws_cognito_user_pools` directive, so the printed directive is the union of all its `Cognito` modes' groups. A client `Owner` therefore passes AppSync on a field meant for staff `Owner`s, and is only refused by the router's pool check. Turning that check off with `enforce_auth=False` leaves the pools unchecked. The check runs in the Lambda function, so a refused caller still costs an invocation.

### Pool names are checked, pool IDs aren't

Every pool named in `auth` or `default_auth` must be a key of the handling router's `user_pools`, or building the schema, and the first event, raise `SchemaError`. The IDs aren't checked against Cognito: a wrong ID makes that pool's users unknown, so `Cognito` modes naming the pool refuse them with `UserPoolNotAllowedError`, while modes naming no pools still allow them. Generating the schema only needs the names, so placeholder IDs are enough when the real ones aren't available, e.g. in CI.

### A sub-router's default is fixed when it's included

`include_router` copies resolvers, so an included router's `default_auth` is fixed onto its fields without their own `auth` when it's included. Changing either router's default afterwards doesn't change fields already included. Fields of routers without a default keep none, so they take the default of whichever router finally handles the events. `enforce_auth` and `multi_auth` always come from the router that handles the event or prints the schema.

### Directives assume Cognito is the default mode

The router can't see the API's configuration, so `multi_auth` must say whether the API has modes besides its Cognito user pool. Without it, only `@aws_auth` is printed, and only for fields limited to groups; AppSync doesn't allow `@aws_auth` on APIs with several modes. With it, `@aws_cognito_user_pools` and `@aws_iam` are printed, which AppSync only enforces on APIs with several modes. The AppSync docs don't say whether the wrong setting is rejected or silently unenforced.

With `multi_auth`, every object type a field reaches gets the directives of every mode that reaches it, through nested models and lists, so types don't rely on the default mode either. Input types, enums and scalars get none, as AppSync doesn't authorise them. A type reached by several fields gets every one of their modes, so its fields are readable by any of them wherever it's returned.

### Directives can be left out without warning

`Router(enforce_auth=False)` turns off the Lambda check, and `sdl(include_auth_directives=False)` or `--no-auth-directives` the directives in the schema. With only one off, the other still applies; with both off, every field is open to callers of the API's default mode. The directives only take effect once the printed schema is deployed.

### The schema is printed from its syntax tree

graphql-core doesn't print applied directives, so `print_sdl` parses graphql-core's printed schema, adds the directives to its syntax tree and prints that. graphql-core's tree printer doesn't keep the blank line before a described field, so described fields follow each other directly.

### Descriptions assume Google-style docstrings

A docstring's sections are lines of only a name and a colon, such as `Args:`, with entries indented beneath as `name: text` or `name (type): text`. Docstrings in other styles, such as reStructuredText `:param name:` fields or NumPy underlined sections, are published whole as the summary. A summary line that is only a word and a colon starts a section, so it and the lines after it are left out. `Page`'s own docstring describes its `items` and `token` fields.

### Generating the files imports the app

`pynamo-appsync` imports the router's module, which runs its module-level code, from the working directory. The module must import without the Lambda's runtime configuration, such as environment variables that only exist when deployed; read those with defaults, or after import. Type and field order follows the order resolvers are registered in, so the schema only changes when the code does.

### Field middleware replaces the router's

A field's `middleware=` replaces its router's list rather than adding to it, so a field needing one extra check lists the router's middleware too. `middleware=[]` runs none. An included router's `middleware` is fixed onto its fields without their own when it's included, as `default_auth` is, so changing either router's afterwards doesn't change fields already included, and nested routers' lists are never merged.

### Middleware runs after the arguments are decoded

Middleware runs after the authorisation check and after the event's arguments are decoded, so a malformed request raises `ArgumentError` without the middleware reading anything. It runs whether or not `enforce_auth` is on, and doesn't see the decoded arguments, only the `Request`. Middleware and resolvers are synchronous; coroutine functions raise `SchemaError` when registered.

### Caller records are checked by type only

`CognitoUser[Staff]` checks the attached record with `isinstance`, so the type must be a class or a union of classes; a generic alias such as `list[Staff]` raises `SchemaError`. The record's contents aren't validated, and attaching another record replaces the first. Only Cognito users carry a record. `request.caller` is built before middleware runs, so it doesn't carry the record; resolvers receive a copy of the user that does.

### `include_router` copies resolvers once

`include_router` copies the resolvers registered on the other router at the time it's
called, so later registrations on that router aren't included. Both routers must use
the same name converter object, since resolver names are converted when registered.

### Generic models may be returned unparametrised

A resolver annotated `-> Page[User]` may return a plain `Page`, such as one of the pages
`DynamoModel.query` yields. The fields published, and the annotations used to encode them, come from the
return annotation, not from the returned object.

## Streams (`pynamo.streams`)

### Changes are matched to models by validation

A change is given to the first model registered for its event that validates its image. Nothing checks the item's key, so a model can accept another item type's changes when its fields are a subset of the other's, or when lax conversions let the other's values through. Register the more specific model first, and give item types a required field the others lack. Generated key attributes such as `PK` and `SK` can't tell models apart, because pydantic ignores attributes a model doesn't declare.

### Images aren't attached to a table

The images passed to handlers are validated with `model_validate`, so they aren't attached or checkpointed like models read with `get`. Calling `put` on one writes the whole item to the default table. To change the item, `update` it, or `get` it and then `put` it.

### A failing handler's change is skipped by default

When a handler raises, the exception is logged and the batch carries on, so that change is never retried. Pass `raise_on_error=True` to fail the invocation instead, which makes Lambda retry the batch.

### An unmatched change blocks its shard

`HandlerNotFoundError` fails the whole invocation, and Lambda retries the batch until the record succeeds or expires from the stream. Records behind it on the same shard wait until then. Register a handler for every item type and event the table produces, or limit retries on the event source mapping with `MaximumRetryAttempts` and `BisectBatchOnFunctionError`.

### Retries repeat changes that were already handled

A failed invocation is retried from the start of the batch, and a timeout from the unfinished record. Handlers that already ran for earlier records in the batch run again. AWS also documents that Kinesis Data Streams for DynamoDB can deliver a change more than once, and out of order. Handlers should be idempotent, and can compare `ApproximateCreationDateTime` or the item's own version if order matters.

### Only Kinesis delivery is supported

Records must come from a Kinesis streaming destination. Lambda events from DynamoDB Streams have a different shape and aren't supported. Each change must carry its item images, otherwise it raises `HandlerNotFoundError`.

### The timeout uses `SIGALRM`

The timeout is scheduled with `signal.alarm`, which replaces any other `SIGALRM` handler while the batch runs. Where `SIGALRM` doesn't exist, such as on Windows, there's no timeout handling. Lambda runs on Linux, so this only affects local runs.

### Handlers are synchronous and their results are ignored

Handlers are plain functions called one record at a time, in batch order. `async def` handlers aren't awaited, and return values are discarded.

## Types (`pynamo.types`)

### `Datetime` stores every value in UTC

`Datetime` converts a value to UTC when it's validated, so the offset it was given with is lost: `12:00+02:00` is read back as `10:00+00:00`. This keeps key text in time order, as every stored value has the same `+00:00` suffix. A naive datetime is rejected rather than assumed to be UTC, as its moment in time is unknown. A plain `datetime` field is also stored as ISO 8601 text, but keeps the offset it was given, or none if it's naive.

### Types with defaults are plain aliases

`DatetimeNow` and the `...Default` UUID types, such as `UUID4Default`, are plain `Annotated` aliases rather than `type` statements, because pydantic ignores a `Field` default inside a `type` alias. The other types are `type` aliases. Either kind is used the same way as an annotation.

### UUID types are text, not `uuid.UUID`

`UUID` and the versioned types, such as `UUID4`, hold a `str`, as DynamoDB and key templates need text. A value is checked to be a UUID, of the type's version if it has one, and rewritten in lowercase hyphenated form, so `0C3E...` and `0c3e...` give the same key. The `...Default` types' defaults aren't validated by pydantic, which is safe here as they're always generated with the right version.

### UUID versions 2, 3 and 5

There's no `UUID2`, as Python's `uuid` module can't make or tell apart DCE security UUIDs; `UUID` accepts them. `UUID3` and `UUID5` have no default, as they're hashes of a namespace and a name the model doesn't know; build them with `uuid.uuid3()` or `uuid.uuid5()`.

### `UUID1` and `UUID6` reveal when and where they were made

Version 1 and 6 UUIDs hold the time they were generated and, by default, the generating host's MAC address. Prefer `UUID7` for time-ordered IDs that are shown to clients, as it holds a timestamp and random bits only.

### `Id` rejects `#`

`#` separates the parts of a key in pynamo's templates, so an `Id` containing one could make two keys look alike, e.g. `ORDER#a#b`. `Id` also rejects whitespace and the empty string. Use `str` for identifiers that need either.

### `Email`, `Telephone` and `UKAddress` only check their shape

`Email` and `Telephone` are matched against simple patterns to avoid extra dependencies, so they accept addresses and numbers that don't exist. `UKAddress` is UK-only and doesn't check its postcode against the postcode format.
