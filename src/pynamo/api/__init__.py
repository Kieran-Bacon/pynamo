"""Serve pydantic models through AWS AppSync, with Lambda as a direct resolver.

`events` types the AppSync Lambda event, `cognito` the Cognito user calling the API,
`errors` the exceptions raised, `resolvers`
the functions resolving root fields, `schema` the GraphQL schema built from them,
`codec` the conversion of arguments and results, and `router` the `Router` tying them
together. The public API is re-exported here.
"""

from .cognito import CognitoDevice, CognitoUser
from .errors import (
    ArgumentError,
    ForbiddenError,
    GraphQLApiError,
    NotCognitoUserError,
    ResolverNotFoundError,
    SchemaError,
)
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
from .router import Router
from .schema import NameConverter

__all__ = [
    "AppSyncEvent",
    "AppSyncInfo",
    "AppSyncRequest",
    "ArgumentError",
    "CognitoDevice",
    "CognitoIdentity",
    "CognitoUser",
    "ForbiddenError",
    "GraphQLApiError",
    "IamIdentity",
    "Identity",
    "LambdaIdentity",
    "NameConverter",
    "NotCognitoUserError",
    "OidcIdentity",
    "PreviousResult",
    "ResolverNotFoundError",
    "Router",
    "SchemaError",
]
