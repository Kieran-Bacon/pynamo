"""Serve pydantic models through AWS AppSync, with Lambda as a direct resolver.

`events` types the AppSync Lambda event, `cognito` and `callers` who is calling the API,
`auth` the authorisation modes allowed to call each field, `exceptions` the
exceptions raised, `resolvers` the functions resolving root fields, `schema` the
GraphQL schema built from them, `codec` the conversion of arguments and results, and
`router` the `Router` tying them together. The public API is re-exported here.
"""

from .auth import AuthMode, Cognito, Iam
from .callers import Caller, IamCaller, Middleware, Request
from .cognito import CognitoDevice, CognitoUser
from .events import (
    AppSyncEvent,
    AppSyncInfo,
    AppSyncRequest,
    CognitoIdentity,
    IamIdentity,
    Identity,
    LambdaIdentity,
    OidcIdentity,
    PreviousResult,
)
from .exceptions import (
    ArgumentError,
    CallerRecordError,
    DeviceNotFoundError,
    ForbiddenError,
    GraphQLApiError,
    NotCognitoUserError,
    NotIamCallerError,
    ResolverNotFoundError,
    SchemaError,
    UnsupportedCallerError,
    UnsupportedError,
    UserPoolNotAllowedError,
)
from .router import Router
from .schema import NameConverter

__all__ = [
    "AppSyncEvent",
    "AppSyncInfo",
    "AppSyncRequest",
    "ArgumentError",
    "AuthMode",
    "Caller",
    "CallerRecordError",
    "Cognito",
    "CognitoDevice",
    "CognitoIdentity",
    "CognitoUser",
    "DeviceNotFoundError",
    "ForbiddenError",
    "GraphQLApiError",
    "Iam",
    "IamCaller",
    "IamIdentity",
    "Identity",
    "LambdaIdentity",
    "Middleware",
    "NameConverter",
    "NotCognitoUserError",
    "NotIamCallerError",
    "OidcIdentity",
    "PreviousResult",
    "Request",
    "ResolverNotFoundError",
    "Router",
    "SchemaError",
    "UnsupportedCallerError",
    "UnsupportedError",
    "UserPoolNotAllowedError",
]
