# Changelog

All notable changes to this project are documented in this file.

## [Unreleased]

### Added

- `groups` on `router.query()` and `router.mutation()` limits a field to members of any of the given Cognito user pool groups. The router checks the caller's groups before the resolver runs, raising the new `ForbiddenError` (also a `PermissionError`) for callers in none of them and `NotCognitoUserError` for callers not signed in with a user pool. `Router(enforce_groups=False)` turns the check off.

- `router.sdl()` prints the AppSync directive enforcing each field's groups: `@aws_auth(cognito_groups: [...])`, or `@aws_cognito_user_pools(cognito_groups: [...])` for routers created with `multi_auth=True` for APIs with additional authorisation modes. `router.sdl(include_group_directives=False)` leaves the directives out, e.g. to test an API without signing in.

- `examples/cognito_groups.py`, a runnable router whose fields are limited to groups.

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
