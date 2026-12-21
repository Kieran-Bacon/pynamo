"""The `Router` that registers resolvers and dispatches AppSync events to them.

Functions are registered as fields of `Query` or `Mutation` with decorators, and the
router is then used as the Lambda handler:

    router = Router()

    @router.query()
    def get_user(user_id: str) -> User: ...

    def lambda_handler(event, context):
        return router(event, context)

Each event names the field it resolves, so it's dispatched straight to that field's
resolver; the GraphQL query isn't parsed or executed again. Middleware registered on the
router runs before each resolver, to refuse callers or attach their record.
`Router.type` hides a model's stored-only fields from the API. `sdl()` prints the schema
to deploy the AppSync API with.
"""

import dataclasses
import inspect
import logging
from collections.abc import Collection, Mapping, Sequence
from types import FunctionType
from typing import Any, Protocol, overload

import pydantic
from graphql import GraphQLSchema
from pydantic.alias_generators import to_camel

from .auth import AuthMode, FieldAuth
from .callers import Middleware, Request
from .codec import decode_arguments, encode_result
from .cognito import UserPools
from .events import AppSyncEvent
from .exceptions import ResolverNotFoundError, SchemaError
from .resolvers import Operation, Resolver
from .schema import NameConverter, PublishedTypes, build_schema, print_sdl

log = logging.getLogger(__name__)

# Named here because `Router.type` hides the built-in `type` in the class's annotations
type _ModelClass = type[pydantic.BaseModel]
"""A pydantic model class."""


class _Decorator(Protocol):
    """A decorator that registers a function and returns it unchanged."""

    def __call__[F: FunctionType](self, func: F, /) -> F:
        """Register `func` and return it."""
        ...


class _TypeDecorator(Protocol):
    """A decorator that registers a model and returns it unchanged."""

    def __call__[M: _ModelClass](self, model: M, /) -> M:
        """Register `model` and return it."""
        ...


def _middleware_of(
    middleware: Sequence[Middleware] | None,
) -> tuple[Middleware, ...] | None:
    """Gather the middleware given to a decorator or router, keeping None as None.

    An empty sequence is kept, as it turns off the inherited middleware.

    Raises:
        SchemaError: If an item isn't callable, or is a coroutine function
    """
    if middleware is None:
        return None
    for item in middleware:
        if not callable(item):
            raise SchemaError(f"middleware must list callables, not {item!r}")
        # Middleware is called synchronously, so a coroutine would never run
        if inspect.iscoroutinefunction(item):
            raise SchemaError(f"Middleware {item!r} must not be async")
    return tuple(middleware)


class Router:
    """Registers resolvers for an AppSync API and resolves its Lambda events.

    Attributes:
        user_pools: The Cognito user pools the API accepts, by name
        default_auth: The authorisation modes of resolvers that don't list their own,
            or None
        enforce_auth: Whether the caller is checked against a resolver's authorisation
            modes before it runs
        multi_auth: Whether the API has authorisation modes besides its Cognito user
            pool, which changes the directives printed
        middleware: The middleware run, in order, before resolvers that don't list
            their own, or None
        _types: The name converter, and the fields published for each model
        _resolvers: Each resolver, by its root type and GraphQL name
        _schema: The schema built from the resolvers, until another, or a type, is
            registered
        _pools_checked: Whether the pool names the resolvers use have been checked since
            the last resolver was added
    """

    def __init__(
        self,
        *,
        name_converter: NameConverter | None = to_camel,
        user_pools: Mapping[str, str] | None = None,
        default_auth: Collection[AuthMode] | None = None,
        enforce_auth: bool = True,
        multi_auth: bool = False,
        middleware: Sequence[Middleware] | None = None,
    ) -> None:
        """Create a router.

        Args:
            name_converter: Converts Python names to GraphQL names; camelCase by
                default, or None to keep Python names
            user_pools: Each Cognito user pool's ID, by the name `Cognito(pools=...)`
                refers to it by, e.g. `{"staff": "eu-west-2_AbC"}`. Only the router
                handling events needs it
            default_auth: The authorisation modes of resolvers that don't list their
                own. Routers included in this one pass their resolvers this default
                unless they have their own
            enforce_auth: Whether to check the caller against a resolver's authorisation
                modes before running it
            multi_auth: Whether the API has authorisation modes besides its Cognito
                user pool, which must be the default mode. Directives are then printed
                for every mode, rather than only `@aws_auth` for groups
            middleware: Checks run in order before resolvers that don't list their
                own, after the caller is authorised. Each is given the `Request`, and
                refuses the call by raising. Routers included in this one pass their
                resolvers this middleware unless they have their own

        Raises:
            SchemaError: If `default_auth` is empty or holds something other than modes,
                or `middleware` holds something other than synchronous callables
            ValueError: If two user pool names share an ID
        """
        # `str` returns a string unchanged, so it keeps the Python names
        self._types = PublishedTypes(name_converter or str)
        self.user_pools = UserPools(user_pools)
        self.default_auth = FieldAuth.of(default_auth)
        self.enforce_auth = enforce_auth
        self.multi_auth = multi_auth
        self.middleware = _middleware_of(middleware)
        self._resolvers: dict[tuple[str, str], Resolver] = {}
        self._schema: GraphQLSchema | None = None
        self._pools_checked = False

    def _add(self, resolver: Resolver) -> None:
        """Add a resolver, dropping the cached schema.

        Raises:
            SchemaError: If a resolver with the same name is already registered
        """
        key = (resolver.operation, resolver.name)
        if key in self._resolvers:
            raise SchemaError(
                f"More than one resolver is named {resolver.name!r} on "
                f"{resolver.operation}"
            )
        self._resolvers[key] = resolver
        self._schema = None
        self._pools_checked = False
        log.debug("Registered resolver %s.%s", resolver.operation, resolver.name)

    def _add_type(self, model: _ModelClass, exclude: Collection[str]) -> None:
        """Hide fields of a model, dropping the cached schema.

        Raises:
            SchemaError: If the model or the names to exclude aren't valid, or the model
                is already registered
        """
        self._types.exclude(model, exclude)
        self._schema = None
        log.debug("Registered type %s", model.__name__)

    def _register(
        self,
        operation: Operation,
        name: str | None,
        description: str | None,
        deprecation_reason: str | None,
        auth: Collection[AuthMode] | None,
        middleware: Sequence[Middleware] | None,
    ) -> _Decorator:
        """Create a decorator registering a function as a field of `operation`.

        Raises:
            SchemaError: If `auth` is empty or holds something other than modes, or
                `middleware` holds something other than synchronous callables
        """
        field_auth = FieldAuth.of(auth)
        field_middleware = _middleware_of(middleware)

        def register[F: FunctionType](func: F) -> F:
            """Register `func` as a resolver and return it unchanged.

            Raises:
                SchemaError: If `func` is a coroutine function or its name is taken
            """
            # Resolvers are called synchronously, so a coroutine would never run
            if inspect.iscoroutinefunction(func):
                raise SchemaError(f"Resolver {func.__name__!r} must not be async")

            self._add(
                Resolver(
                    func=func,
                    operation=operation,
                    name=name or self.name_converter(func.__name__),
                    description=description,
                    deprecation_reason=deprecation_reason,
                    auth=field_auth,
                    middleware=field_middleware,
                )
            )
            return func

        return register

    def _check_pools(self) -> None:
        """Check every user pool the resolvers name is one of the router's pools.

        Raises:
            SchemaError: If a resolver names a pool missing from `user_pools`
        """
        for resolver in self._resolvers.values():
            auth = resolver.auth or self.default_auth
            unknown = (
                sorted(auth.pool_names - self.user_pools.ids.keys()) if auth else []
            )
            if unknown:
                raise SchemaError(
                    f"Resolver {resolver.name!r} names user pools the router has no ID "
                    f"for: {', '.join(unknown)}"
                )
        self._pools_checked = True

    @property
    def name_converter(self) -> NameConverter:
        """Converts Python names to GraphQL field, argument and resolver names."""
        return self._types.converter

    def query(
        self,
        name: str | None = None,
        *,
        description: str | None = None,
        deprecation_reason: str | None = None,
        auth: Collection[AuthMode] | None = None,
        middleware: Sequence[Middleware] | None = None,
    ) -> _Decorator:
        """Register a function as a field of `Query`.

        Args:
            name: The field's GraphQL name; defaults to the converted function name
            description: The field's description; defaults to the summary of the
                function's docstring, whose `Args:` describe the arguments
            deprecation_reason: Marks the field deprecated, giving the reason
            auth: The authorisation modes allowed to call the field, such as
                `[Cognito(pools=["staff"]), Iam()]`; defaults to the router's
                `default_auth`
            middleware: The middleware run before the resolver, replacing the
                router's; defaults to the router's `middleware`, and `[]` runs none

        Raises:
            SchemaError: If `auth` is empty or holds something other than modes, or
                `middleware` holds something other than synchronous callables
        """
        return self._register(
            "Query", name, description, deprecation_reason, auth, middleware
        )

    def mutation(
        self,
        name: str | None = None,
        *,
        description: str | None = None,
        deprecation_reason: str | None = None,
        auth: Collection[AuthMode] | None = None,
        middleware: Sequence[Middleware] | None = None,
    ) -> _Decorator:
        """Register a function as a field of `Mutation`.

        Args:
            name: The field's GraphQL name; defaults to the converted function name
            description: The field's description; defaults to the summary of the
                function's docstring, whose `Args:` describe the arguments
            deprecation_reason: Marks the field deprecated, giving the reason
            auth: The authorisation modes allowed to call the field, such as
                `[Cognito(pools=["staff"]), Iam()]`; defaults to the router's
                `default_auth`
            middleware: The middleware run before the resolver, replacing the
                router's; defaults to the router's `middleware`, and `[]` runs none

        Raises:
            SchemaError: If `auth` is empty or holds something other than modes, or
                `middleware` holds something other than synchronous callables
        """
        return self._register(
            "Mutation", name, description, deprecation_reason, auth, middleware
        )

    @overload
    def type[M: _ModelClass](self, model: M, *, exclude: Collection[str]) -> M:
        """Register a model directly."""

    @overload
    def type(self, *, exclude: Collection[str]) -> _TypeDecorator:
        """Create a decorator registering a model."""

    def type(
        self, model: _ModelClass | None = None, *, exclude: Collection[str]
    ) -> _ModelClass | _TypeDecorator:
        """Hide fields of a pydantic model, such as stored-only ones, from the API. E.g.

            router.type(Evidence, exclude=["file_key"])

            @router.type(exclude=["internal_note"])
            class Device(BaseModel): ...

        The fields are left out of the model's object and input types, results and
        accepted arguments, for every resolver of this router and any including it. They
        are hidden from the model's subclasses too.

        Args:
            model: The model, or None to use the result as a class decorator
            exclude: The Python names of the fields or public annotated properties

        Returns:
            The model unchanged, or the decorator, which returns it unchanged

        Raises:
            SchemaError: If `model` isn't a pydantic model or is already registered, or
                `exclude` is a string or names something the model doesn't publish
        """

        def register[M: _ModelClass](model: M) -> M:
            """Register `model` and return it unchanged.

            Raises:
                SchemaError: As `type` does
            """
            self._add_type(model, exclude)
            return model

        return register if model is None else register(model)

    def include_router(self, router: Router) -> None:
        """Add another router's resolvers and type settings to this one.

        Both are copied, so ones registered on `router` afterwards aren't included. A
        type's settings apply to every resolver of this router. Resolvers without their
        own authorisation modes take `router`'s `default_auth` if it has one, and
        otherwise this router's; likewise resolvers without their own middleware take
        `router`'s `middleware`.

        Raises:
            SchemaError: If the routers convert names differently, a resolver's name is
                already taken, or both have settings for the same type
        """
        # Resolver names were converted when registered, so must match this router's
        if router.name_converter is not self.name_converter:
            raise SchemaError("Included routers must use the same name converter")
        for resolver in router._resolvers.values():
            # The nearest router's default wins, so fix the included router's on now
            if resolver.auth is None and router.default_auth is not None:
                resolver = dataclasses.replace(resolver, auth=router.default_auth)
            if resolver.middleware is None and router.middleware is not None:
                resolver = dataclasses.replace(resolver, middleware=router.middleware)
            self._add(resolver)
        for model, excluded in router._types.excluded.items():
            self._add_type(model, excluded)

    def schema(self) -> GraphQLSchema:
        """Build the GraphQL schema of the registered resolvers, reusing it until changed.

        Raises:
            SchemaError: If a resolver can't be represented in the schema, or names a
                user pool the router has no ID for
        """
        if self._schema is None:
            log.debug("Building the schema from %s resolvers", len(self._resolvers))
            self._check_pools()
            self._schema = build_schema(
                self._resolvers.values(), self._types, self.default_auth
            )
        return self._schema

    def sdl(self, include_auth_directives: bool = True) -> str:
        """Print the schema as SDL to deploy the AppSync API with.

        Args:
            include_auth_directives: Whether fields carry the AppSync directives
                enforcing their authorisation modes; leave them out to deploy an API
                open to every caller of its default mode, e.g. for testing

        Raises:
            SchemaError: If a resolver can't be represented in the schema
        """
        schema = self.schema()
        multi_auth = self.multi_auth if include_auth_directives else None
        return print_sdl(schema, multi_auth)

    def resolver_manifest(self) -> list[dict[str, str]]:
        """List the root fields the Lambda function must be attached to as a resolver.

        Returns:
            A `{"type": ..., "field": ...}` entry per resolver, with GraphQL names,
            sorted by type and then field so the list is stable
        """
        manifest = [
            {"type": operation, "field": name}
            for operation, name in sorted(self._resolvers)
        ]
        return manifest

    def __call__(self, event: AppSyncEvent, context: object = None) -> Any:
        """Resolve an AppSync event; usable as the Lambda handler.

        Args:
            event: The event AppSync invoked the function with
            context: The Lambda context, which isn't used

        Returns:
            The field's value, as JSON for AppSync

        Raises:
            ResolverNotFoundError: If no resolver is registered for the event's field
            ArgumentError: If the event's arguments don't match the resolver
            ForbiddenError: If the caller isn't allowed by any of the resolver's
                authorisation modes, and the router enforces them
            UserPoolNotAllowedError: If the caller is a user of a pool the resolver
                doesn't allow, and the router enforces authorisation
            NotCognitoUserError: If the resolver asks for a `CognitoUser`, and the
                caller isn't one; likewise `NotIamCallerError` and
                `UnsupportedCallerError` for `IamCaller` and `Caller`
            CallerRecordError: If the resolver asks for a `CognitoUser[R]`, and the
                middleware attached no `R` record
            SchemaError: On the first event, if a resolver names a user pool the router
                has no ID for

        Middleware may raise any exception of its own to refuse the call.
        """
        info = event["info"]
        log.info("Resolving %s.%s", info["parentTypeName"], info["fieldName"])
        resolver = self._resolvers.get((info["parentTypeName"], info["fieldName"]))
        if resolver is None:
            raise ResolverNotFoundError(
                f"No resolver is registered for "
                f"{info['parentTypeName']}.{info['fieldName']}"
            )
        # A misnamed pool would lock its users out, so fail clearly instead
        if not self._pools_checked:
            self._check_pools()

        # Refuse callers the resolver doesn't allow before doing any work
        request = Request(event, self.user_pools)
        auth = resolver.auth or self.default_auth
        if self.enforce_auth and auth is not None:
            auth.check(request.caller, f"{resolver.operation}.{resolver.name}")

        kwargs = decode_arguments(resolver, event.get("arguments") or {}, self._types)
        # Run the checks, which may attach the caller's record, once arguments are valid
        middleware = (
            resolver.middleware if resolver.middleware is not None else self.middleware
        )
        for check in middleware or ():
            check(request)

        # Add the parameters built from the request, such as the event or the caller
        for name, build in resolver.injected.items():
            kwargs[name] = build(request)

        result = resolver.func(**kwargs)
        return encode_result(
            result,
            resolver.return_annotation,
            info["selectionSetList"],
            self._types,
        )
