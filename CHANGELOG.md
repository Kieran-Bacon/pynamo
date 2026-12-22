# Changelog

All notable changes to this project are documented in this file.

## [0.1.0b13] - 2026-12-22

### Fixed

- `DynamoModel.put` after a `patch` that created a `dict[K, Model]` field updates only the changed entries. It sent the whole mapping, which could overwrite entries other writers had added.

## [0.1.0b12] - 2026-12-22

### Added

- `Router.type(Model, exclude=[...])`, also usable as a class decorator, hides fields or properties of a pydantic model, such as an S3 key, from the router's schema, results and accepted arguments. It covers the model's subclasses, and `include_router` copies it. `SchemaError` is raised for a name the model doesn't publish, a model registered twice, or a required field hidden from a model used as an input type.

- `DynamoModel.patch(changes)` updates a model's item with a mapping of changes, as the classmethod `update` does, when the model is already in hand. The item is found by the model's primary key. Afterwards the model takes the stored item and is attached and checkpointed, so local edits not yet put are replaced.

- `UnsupportedError`, exported from `pynamo.api`, for actions the caller asked for that can't be performed. `UnsupportedCallerError` is now a subclass of it, and is still a `PermissionError`.

### Changed

- `dict[K, Model]`, for a pydantic model, is published in results as a list of `<Model>Entry` types with a `key` and a `value`, rather than as `AWSJSON`. Clients must select the fields they want, and receive a list. This is a breaking change for APIs returning such a mapping. Other dicts are still `AWSJSON`.

- A `dict` holding models raises `SchemaError` when used in an argument or input type, or when a result nests the models any deeper, e.g. `dict[str, list[Model]]`. Both were published as `AWSJSON`, which would bypass hidden fields. This is a breaking change.

- `DynamoModel.put` on a checkpointed model updates only the added, changed and removed entries of a `dict[K, Model]` field, so processes adding different entries to the same item no longer overwrite each other. It sent the whole mapping. Other fields are still sent whole.

- `Router.name_converter` is read-only. Pass it when creating the router.

## [0.1.0b11] - 2026-12-21

### Added

- `ItemNotFoundError` and `MissingAttributeError`, exported from `pynamo.models`. Both are `KeyError`s. `get` and `update` raise `ItemNotFoundError` when no item has the key. `MissingAttributeError` is raised when a key mapping is missing an attribute the key is built from.

- `DynamoModel.find(key)` gets an item as `get` does, but returns None when no item has the key rather than raising `ItemNotFoundError`.

- `Cognito(exclude_groups=[...])` refuses a user in any of the named groups, even if they're in an allowed group. The `ForbiddenError` names the excluded groups the user is in. AppSync's directives can't refuse a group, so the exclusion is only checked in the Lambda function and isn't printed in the schema.

### Changed

- A key mapping missing an attribute, e.g. in `get`, `update`, `remove`, `query` or a `DynamoCollection` query, raises `MissingAttributeError` rather than `ValueError`. Its message names the missing attribute. This is a breaking change for code catching `ValueError` for it.

- `pynamo.api.errors` is renamed `pynamo.api.exceptions`. Imports from `pynamo.api` are unchanged. This is a breaking change for code importing from `pynamo.api.errors`.

## [0.1.0b10] - 2026-12-21

### Changed

- `CognitoUser.devices()` returns a dict of `CognitoDevice`s keyed by device key, so a device can be looked up directly. It returned a list. This is a breaking change for code that indexes or iterates the result as a list.

- `CognitoDevice` holds the `user_pool_id` and `username` of the user it belongs to, rather than a `user`, so it can be used without a `CognitoUser`. Its logs name the device by its key alone. This is a breaking change for code that reads `device.user` or calls `from_response` with a user.

- Items a `DynamoCollection` query returns that fail validation are logged at `WARNING`, as a model's `query` and `scan` do, naming the item's model, primary key, table and each failing field and error type, without the item's stored values. They were logged whole at `DEBUG`.

- `DynamoStreamHandler` no longer puts item values in its logs or errors. A handler's failure is logged with the item's primary key rather than its old and new images, a model rejecting a change is logged at `DEBUG` by each failing field and error type, and `HandlerNotFoundError` names the item by its key rather than quoting it.

- `DynamoStreamHandler.parse_record` raises `HandlerNotFoundError` when a change's new image doesn't validate as the model its old image did, rather than pydantic's `ValidationError`, which quotes the values. This is a breaking change for code catching `ValidationError` from it.

- Errors no longer quote user data, as Lambda logs uncaught exceptions. Validation errors from a `DynamoModel`, including from `get` and `update`, leave out the failing value (it's still in the error's `errors()`), and `DynamoCollection` names an item that belongs to none of its models by its primary key rather than quoting it.

- `ArgumentError` messages, which AppSync passes to the client, say which argument or field is invalid and why, without quoting the value sent. Clients that match on the old text will need updating.

### Added

- `CognitoUser.device(key)` gets one device by its key without listing the user's other devices. It raises the new `DeviceNotFoundError` if Cognito finds no device with that key for the user, or no pool with the user's pool ID, with Cognito's error as its cause. It uses Cognito's `AdminGetDevice`, so the Lambda function needs the `cognito-idp:AdminGetDevice` permission on the pool.

- The classmethods `CognitoDevice.get_all(user_pool_id, username)` and `CognitoDevice.get(user_pool_id, username, key)` get a user's devices without a `CognitoUser`, such as outside a resolver. The user's `devices()` and `device(key)` call them.

- `ParsedChange.keys`, the primary key of the changed item.

## [0.1.0b9] - 2026-12-17

### Added

- Router middleware: `Router(middleware=[...])` lists checks run in order before every resolver, after the caller is authorised and the arguments decoded. Each is given the `Request`, now exported with the `Middleware` type, and refuses the call by raising. A field's `middleware=` replaces the router's, and `middleware=[]` turns it off. Included routers pass their middleware to fields without their own, as with `default_auth`. Schemas and resolver manifests are unchanged.

- Caller records: middleware attaches the caller's record with `request.attach_record(record)`, and a resolver asking for `CognitoUser[Staff]` (or `CognitoUser[Staff | ClientStaff]`) reads it as `user.record`, typed accordingly. A missing record, or one of another type, raises the new `CallerRecordError` before the resolver runs. `CognitoUser` without a type parameter behaves as before.

### Changed

- `DynamoModel.query`, `DynamoModel.scan`, their `*_pages` forms and `DynamoCollection` raise `ValueError` when DynamoDB rejects a request, with boto3's `ClientError` as its `__cause__`, as `get`, `put`, `delete`, `remove` and `update` already did. This is a breaking change for code catching `ClientError` from them.

- The Considerations page is merged into the guides: each limitation is now described beside the feature it affects, or in a Considerations section at the end of the models guide. The guides now describe how each part reports errors, and leave out implementation details.

## [0.1.0b8] - 2026-12-17

### Changed

- `DynamoModel.query`, `DynamoModel.scan` and `DynamoCollection.query` send one DynamoDB request and return its `Page` (or `CollectionPage`), rather than yielding every page, so a resolver can return `Post.query(..., start_token=token)` directly. This is a breaking change: code iterating over them should use the new `*_pages` methods.

- Items a model's `query` or `scan` returns that fail validation are logged at `WARNING` rather than `DEBUG`, naming the item's primary key, the table and each failing field and error type, without the item's stored values.

### Added

- `DynamoModel.query_pages`, `DynamoModel.scan_pages` and `DynamoCollection.query_pages`, which iterate over a page per request until DynamoDB has no more.

### Fixed

- Invalid query and scan arguments, such as a missing partition key value or a `limit` below 1, raise when the method is called, rather than when the first page is read.

## [0.1.0b7] - 2026-12-01

### Added

- `pynamo.types.UUID`, a UUID of any version, and `UUIDDefault`, which defaults to a new version 4 UUID, for fields that are UUIDs without a fixed version.

- `pynamo.types.UUID1`, `UUID3`, `UUID5`, `UUID6`, `UUID7` and `UUID8`, validated like `UUID4`, with `UUID1Default`, `UUID6Default`, `UUID7Default` and `UUID8Default` generating new values. Versions 3 and 5 are made from a namespace and name, so they have no default.

- Every UUID type is published as the GraphQL `ID` scalar.

## [0.1.0b6] - 2026-11-30

### Added

- Documentation published on Read the Docs at https://aws-pynamo.readthedocs.io, built with MkDocs from the guides in `docs/`, with an API reference generated from the docstrings. The README now lives at the top of the repository.

- Authorisation modes on fields: `auth=[Cognito(pools=..., groups=...), Iam()]` on `router.query()` and `router.mutation()` lists who may call a field, any one mode being enough. `Router(user_pools={"staff": "<pool id>", ...})` names the API's Cognito user pools for `Cognito(pools=...)`, and `Router(default_auth=...)` applies to fields without their own `auth`. An included router passes its `default_auth` to its fields without their own, falling back to the including router's.

- The router checks the caller against a field's modes before the resolver runs, including the caller's user pool, which AppSync's group directives can't tell apart. A user of a pool the field doesn't allow raises the new `UserPoolNotAllowedError`, and other refused callers the new `ForbiddenError`, both `PermissionError`s. `Router(enforce_auth=False)` turns the check off.

- `router.sdl()` prints each field's AppSync directives: `@aws_cognito_user_pools` (with `cognito_groups` when every `Cognito` mode names groups) and `@aws_iam`, for routers created with `multi_auth=True`. Every object type a field reaches, through nested models and lists, gets the directives of every mode reaching it. Without `multi_auth`, fields limited to groups get `@aws_auth(cognito_groups: [...])`. `router.sdl(include_auth_directives=False)` leaves the directives out, e.g. to test an API.

- `IamCaller` and `Caller` (a `CognitoUser` or `IamCaller`) can be passed to resolvers like `CognitoUser`, raising the new `NotIamCallerError` and `UnsupportedCallerError` for other callers. `CognitoUser.pool` is the name the router gives the user's pool.

- `router.resolver_manifest()` lists the root fields to attach the Lambda function to, as `{"type", "field"}` entries sorted by type and field.

- `pynamo-appsync`, also run as `python -m pynamo.api.generate`, writes `schema.graphql` and `resolvers.json` from a router given as `module:attribute`. `--check` exits with status 1 if either file is out of date, for CI, ignoring line endings.

- `examples/auth.py`, a runnable API with two user pools and IAM.

### Changed

- Descriptions come from Google-style docstrings: a type's or field's description is its docstring's prose before any section, rather than the whole docstring. A model's `Attributes:` entries, including its base classes', describe its fields, and a resolver's `Args:` entries its arguments.

- The schema is printed from graphql-core's syntax tree, so there's no blank line before a described field.

## [0.1.0b5] - 2026-11-30

### Added

- `pynamo.api.CognitoUser`: a resolver parameter annotated `CognitoUser` is passed the Cognito user pool user calling the API, built from the event's identity, instead of being a GraphQL argument. It has the user's `sub`, `username`, `groups` and token `claims`, and their pool's `user_pool_id` and `region`. Callers not signed in with a user pool raise the new `NotCognitoUserError`, which is also a `PermissionError`.

- Device management for Cognito users: `CognitoUser.devices()` lists the devices the pool tracks for the user as `CognitoDevice`s, which can be forgotten with `forget()` or marked remembered with `set_remembered()`. These use Cognito's admin APIs, so the Lambda function needs the `cognito-idp:AdminListDevices`, `cognito-idp:AdminForgetDevice` and `cognito-idp:AdminUpdateDeviceStatus` permissions on the pool.

- `mypy-boto3-cognito-idp` is a new dependency, for the typed Cognito client.

## [0.1.0b4] - 2026-11-28

### Added

- `pynamo.types.UUID4Default`, a `UUID4` with a random default. It's published as the GraphQL `ID` scalar.

### Changed

- **Breaking:** `pynamo.types.UUID4` no longer has a default, so leaving it out raises a validation error. Use `UUID4Default` for fields that should be generated, or `UUID4 | None = None` for optional ones.

## [0.1.0b3] - 2026-11-28

### Added

- `pynamo.types`, common field types that are safe to write to DynamoDB as they're dumped: `Datetime` (timezone-aware, stored as UTC ISO 8601 text), `DatetimeNow`, `UUID4` (a validated version 4 UUID with a random default), `Id`, `Email`, `Telephone` and the `UKAddress` model.

- Floats and datetimes are converted automatically when sent to DynamoDB, so `float`, `datetime`, `date` and `time` fields can be written without `Decimal` or `pynamo.types.Datetime`. Floats are stored as `Decimal`s of their shortest text, and datetimes, dates and times as `isoformat()` text. Column key values, filter values and comparator operands are converted the same way, so lookups match what was stored.

- Secondary indexes are sparse: when an attribute a local or global secondary index is built from is `None`, its keys aren't written, so the item is left out of the index instead of being stored under a key like `BUILDING#None`. This allows indexes on optional attributes, such as foreign keys. Setting the attribute to `None` with `put` or `update` removes the index's keys.

- Logging through the standard `logging` module, under per-module loggers such as `pynamo.models.base`, so `logging.getLogger("pynamo")` configures them all. `INFO` records each DynamoDB operation (`get`, `put`, `update`, `delete`, `remove`, `query`, `scan` and collection queries) and each AppSync field a `Router` resolves. `DEBUG` adds the detail: each page read and its invalid items, `put`s skipped because nothing changed, how a query splits values between the key condition and filters, models a stream change was rejected by, and resolver and handler registrations.

### Changed

- `get`, `remove` and `update` no longer need a key for models whose key templates reference no attributes, such as single-item settings models: `Settings.get()`, `Settings.update(changes={...})` and `Settings.remove()`. Leaving the key out on a model whose key needs attribute values still raises `ValueError`.

- Fields and arguments typed `pynamo.types.Id` or `pynamo.types.UUID4` are published as the GraphQL `ID` scalar instead of `String`, including when nullable or inside lists.

- `update` rewrites every key of a secondary index built from a changed attribute, not only the key the attribute is in, so it needs values for all of the index's attributes unless one is `None`.

- Datetimes in key templates are written with `isoformat()` when the template field has no format spec, so `{created}` becomes `2026-01-02T03:04:05+00:00` rather than `2026-01-02 03:04:05+00:00`. Keys stored with the old format won't match; add a format spec or `!s` conversion to keep it.

## [0.1.0b2] - 2026-11-21

### Changed

- The package is renamed from `tidal` to `pynamo`, published as `aws-pynamo`.

- Models are configured with a `Meta` class, and conditions and updates are rebuilt around it. `DynamoCollection` queries several models that share a partition at once.

## [0.1.0b1]

- First beta release.
