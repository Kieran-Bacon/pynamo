"""Exceptions raised while building a GraphQL schema or resolving an AppSync event.

AppSync reports an exception raised by a direct Lambda resolver to the client with the
exception's class name as the `errorType`, so these names are part of the API's contract.
"""


class GraphQLApiError(Exception):
    """Base class for every error raised by this package."""


class SchemaError(GraphQLApiError):
    """A resolver or model can't be represented in a GraphQL schema.

    Raised when the schema is built, e.g. for an unsupported annotation or a missing
    return annotation, so mistakes surface at deploy time rather than per request.
    """


class ResolverNotFoundError(GraphQLApiError):
    """An event names a type and field that no resolver is registered for."""


class ArgumentError(GraphQLApiError):
    """An event's arguments don't match the resolver's signature."""


class NotCognitoUserError(GraphQLApiError, PermissionError):
    """A resolver asked for a `CognitoUser`, but the caller isn't signed in with Cognito.

    Raised for callers authorised by an API key, IAM, OpenID Connect or a Lambda
    authoriser, which have no user pool user to build.
    """


class NotIamCallerError(GraphQLApiError, PermissionError):
    """A resolver asked for an `IamCaller`, but the caller isn't authorised by IAM."""


class UnsupportedError(GraphQLApiError):
    """The caller asked for an action that can't be performed.

    Base class for errors where the request is understood but isn't supported, e.g. for
    this kind of caller. Subclass it to name the specific reason.
    """


class UnsupportedCallerError(UnsupportedError, PermissionError):
    """A resolver asked for a `Caller`, but the caller is neither Cognito nor IAM.

    Raised for callers authorised by an API key, OpenID Connect or a Lambda authoriser.
    """


class CallerRecordError(GraphQLApiError, PermissionError):
    """A resolver asked for a `CognitoUser` carrying a record of a type it doesn't have.

    Raised when the router's middleware attached no record to the caller, or attached
    one that isn't an instance of the type the resolver's `CognitoUser[...]` names.
    """


class DeviceNotFoundError(GraphQLApiError, LookupError):
    """Cognito found no device with the key asked for, for the user in their pool.

    Cognito reports a missing user pool the same way, so this also covers a
    `CognitoUser` built with a wrong pool ID. Cognito's own error is the `__cause__`.
    """


class ForbiddenError(GraphQLApiError, PermissionError):
    """The caller isn't allowed to use a field by any of its authorisation modes."""


class UserPoolNotAllowedError(ForbiddenError):
    """The caller is a Cognito user, but from a user pool the field doesn't allow."""
