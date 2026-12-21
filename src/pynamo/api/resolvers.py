"""Functions registered as fields of the `Query` and `Mutation` types.

A `Resolver` records a function and how it appears in the schema. Its parameters are
the field's GraphQL arguments, except those annotated with an injected type, which are
built from the invoking event instead: `AppSyncEvent` is passed the event itself, and
`CognitoUser`, `IamCaller` and `Caller` the caller. `CognitoUser[Staff]` is passed a user
carrying the `Staff` record middleware attached. A resolver may also list the
authorisation modes allowed to call it, and the middleware run before it. Annotations are resolved on first use rather
than when the function is registered, so they can reference classes defined after it.
"""

import functools
import inspect
import typing
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple

from .auth import FieldAuth
from .callers import Caller, CognitoUser, IamCaller, Middleware, Request
from .docstrings import Docstring, parse_docstring
from .events import AppSyncEvent
from .exceptions import SchemaError

type Operation = Literal["Query", "Mutation"]
"""The root type a resolver is a field of."""

_INJECTED: dict[Any, Callable[[Request], Any]] = {
    AppSyncEvent: lambda request: request.event,
    CognitoUser: Request.require_cognito_user,
    IamCaller: Request.require_iam_caller,
    Caller: Request.require_caller,
}
"""Each type passed to a parameter from the request, with how it's built from it."""


def _record_builder(name: str, hint: Any) -> Callable[[Request], Any]:
    """Build how a `CognitoUser[R]` parameter is passed its user, checking the record.

    Args:
        name: The resolver's GraphQL name, for the error message
        hint: The parameter's annotation, `CognitoUser` itself or parametrised

    Raises:
        SchemaError: If `R` isn't a class or a union of classes
    """
    (record_type,) = typing.get_args(hint) or (None,)
    if record_type is None:
        return Request.require_cognito_user
    # The record is checked with `isinstance`, which only classes and their unions allow
    classes = typing.get_args(record_type) or (record_type,)
    if typing.get_origin(record_type) not in (None, typing.Union) or not all(
        isinstance(cls, type) for cls in classes
    ):
        raise SchemaError(
            f"Resolver {name!r} must name a class or a union of classes as its "
            f"CognitoUser record type, not {record_type!r}"
        )
    return functools.partial(Request.require_cognito_user, record_type=record_type)


class Argument(NamedTuple):
    """A resolver parameter exposed as a GraphQL argument.

    Attributes:
        annotation: The parameter's resolved type annotation
        has_default: Whether the parameter has a default, making the argument optional
    """

    annotation: Any
    has_default: bool


@dataclass(frozen=True)
class Resolver:
    """A function resolving a field of `Query` or `Mutation`.

    Attributes:
        func: The function called to resolve the field
        operation: The root type the field belongs to
        name: The field's GraphQL name
        description: The field's description in the schema, or None to use the
            function's docstring summary
        deprecation_reason: Why the field is deprecated, or None if it isn't
        auth: The authorisation modes allowed to call the field, or None to use the
            router's default
        middleware: The middleware run before the resolver, in order, or None to use
            the router's
    """

    func: Callable[..., Any]
    operation: Operation
    name: str
    description: str | None = None
    deprecation_reason: str | None = None
    auth: FieldAuth | None = None
    middleware: tuple[Middleware, ...] | None = None

    @functools.cached_property
    def _hints(self) -> dict[str, Any]:
        """Resolve the function's annotations, keeping `Annotated` metadata.

        Raises:
            SchemaError: If an annotation references a name that isn't defined
        """
        try:
            return typing.get_type_hints(self.func, include_extras=True)
        except NameError as error:
            raise SchemaError(
                f"Resolver {self.name!r} has an annotation that can't be resolved: {error}"
            ) from error

    @functools.cached_property
    def _parameters(self) -> dict[str, inspect.Parameter]:
        """Get the function's parameters, which must all be passable by keyword.

        Raises:
            SchemaError: If a parameter is positional-only, `*args` or `**kwargs`
        """
        parameters = dict(inspect.signature(self.func).parameters)
        for parameter in parameters.values():
            # Arguments are passed by name, so each parameter must accept a keyword
            if parameter.kind not in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                raise SchemaError(
                    f"Resolver {self.name!r} parameter {parameter.name!r} must be "
                    "passable by keyword"
                )
        return parameters

    @functools.cached_property
    def injected(self) -> dict[str, Callable[[Request], Any]]:
        """The parameters built from the request rather than passed as arguments.

        Returns:
            How to build each parameter's value from the request, by parameter name

        Raises:
            SchemaError: If more than one parameter is annotated with the same
                injected type, or a `CognitoUser` names a record type that isn't a
                class or a union of classes
        """
        injected = {}
        for injected_type, build in _INJECTED.items():
            # `CognitoUser[R]` is matched by its origin, `CognitoUser`
            names = [
                name
                for name in self._parameters
                if (typing.get_origin(hint := self._hints.get(name)) or hint)
                is injected_type
            ]
            # Each injected type may be asked for once, as a second copy is redundant
            if len(names) == 1 and injected_type is CognitoUser:
                injected[names[0]] = _record_builder(self.name, self._hints[names[0]])
            elif len(names) == 1:
                injected[names[0]] = build
            elif names:
                raise SchemaError(
                    f"Resolver {self.name!r} has more than one "
                    f"{injected_type.__name__} parameter"
                )
        return injected

    @functools.cached_property
    def arguments(self) -> dict[str, Argument]:
        """Each parameter exposed as a GraphQL argument, by its Python name.

        Raises:
            SchemaError: If a parameter has no annotation, or can't be passed by keyword
        """
        arguments = {}
        for name, parameter in self._parameters.items():
            # Injected parameters are built by the router, not passed by the caller
            if name in self.injected:
                continue
            if name not in self._hints:
                raise SchemaError(
                    f"Resolver {self.name!r} parameter {name!r} has no type annotation"
                )
            arguments[name] = Argument(
                annotation=self._hints[name],
                has_default=parameter.default is not inspect.Parameter.empty,
            )
        return arguments

    @functools.cached_property
    def docstring(self) -> Docstring:
        """The function's docstring, describing the field and its arguments."""
        docstring = parse_docstring(self.func.__doc__)
        return docstring

    @functools.cached_property
    def return_annotation(self) -> Any:
        """The function's resolved return annotation.

        Raises:
            SchemaError: If the function has no return annotation, or returns None
        """
        annotation = self._hints.get("return", inspect.Parameter.empty)
        # A GraphQL field must have a type, so the return type is required
        if annotation is inspect.Parameter.empty or annotation is type(None):
            raise SchemaError(
                f"Resolver {self.name!r} must annotate the type it returns"
            )
        return annotation
