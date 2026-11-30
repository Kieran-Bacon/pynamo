"""Who is calling the API, built from the identity in each AppSync event.

A resolver parameter annotated with one of these types is passed the caller instead of
being a GraphQL argument:

- `CognitoUser`: a user signed in with a Cognito user pool, or `NotCognitoUserError`
- `IamCaller`: a caller signing its requests with AWS IAM, or `NotIamCallerError`
- `Caller`: either of them, or `UnsupportedCallerError` for any other caller, such as
  one using an API key

`Request` builds the caller once per event, so the router's authorisation check and the
resolver's parameters share it.
"""

import functools
from dataclasses import dataclass
from typing import Self, cast

from .cognito import CognitoUser, UserPools
from .errors import NotCognitoUserError, NotIamCallerError, UnsupportedCallerError
from .events import AppSyncEvent, IamIdentity


@dataclass(frozen=True)
class IamCaller:
    """The caller of an API authorised by AWS IAM, such as a backend service.

    Attributes:
        account_id: The AWS account the caller's credentials belong to
        user_arn: The ARN of the IAM user or assumed role that signed the request
        username: The IAM username, or the role's session ID
        source_ip: The IP addresses the request came through
        cognito_identity_pool_id: The Cognito identity pool, if the credentials came
            from one
        cognito_identity_id: The caller's Cognito identity, if the credentials came
            from an identity pool
    """

    account_id: str
    user_arn: str
    username: str
    source_ip: tuple[str, ...]
    cognito_identity_pool_id: str | None
    cognito_identity_id: str | None

    @classmethod
    def from_event(cls, event: AppSyncEvent) -> Self:
        """Build the IAM caller from an AppSync event's identity.

        Raises:
            NotIamCallerError: If the caller isn't authorised by IAM
        """
        identity = event["identity"]
        # Of the identities, only IAM's has an account ID and user ARN
        if identity is not None and "accountId" in identity and "userArn" in identity:
            # Type checkers can't narrow the union of identities by its keys
            iam_identity = cast(IamIdentity, identity)
            return cls(
                account_id=iam_identity["accountId"],
                user_arn=iam_identity["userArn"],
                username=iam_identity["username"],
                source_ip=tuple(iam_identity["sourceIp"]),
                cognito_identity_pool_id=iam_identity["cognitoIdentityPoolId"],
                cognito_identity_id=iam_identity["cognitoIdentityId"],
            )
        raise NotIamCallerError("The caller isn't authorised by IAM")


type Caller = CognitoUser | IamCaller
"""A caller pynamo can identify: a Cognito user pool user or an IAM caller."""


@dataclass
class Request:
    """An event being resolved, and the caller it came from.

    Attributes:
        event: The event AppSync invoked the function with
        user_pools: The user pools the API accepts, which name a Cognito user's pool
    """

    event: AppSyncEvent
    user_pools: UserPools

    @functools.cached_property
    def caller(self) -> Caller | None:
        """The caller, or None if they're neither a Cognito user nor an IAM caller."""
        try:
            return CognitoUser.from_event(self.event, self.user_pools)
        except NotCognitoUserError:
            pass
        try:
            return IamCaller.from_event(self.event)
        except NotIamCallerError:
            return None

    def require_caller(self) -> Caller:
        """Get the caller, which must be a Cognito user or an IAM caller.

        Raises:
            UnsupportedCallerError: If the caller is neither, e.g. uses an API key
        """
        caller = self.caller
        if caller is not None:
            return caller
        raise UnsupportedCallerError("The caller isn't a Cognito user or an IAM caller")

    def require_cognito_user(self) -> CognitoUser:
        """Get the caller, which must be signed in with a Cognito user pool.

        Raises:
            NotCognitoUserError: If the caller isn't signed in with a user pool
        """
        caller = self.caller
        if isinstance(caller, CognitoUser):
            return caller
        raise NotCognitoUserError("The caller isn't signed in with a Cognito user pool")

    def require_iam_caller(self) -> IamCaller:
        """Get the caller, which must be authorised by IAM.

        Raises:
            NotIamCallerError: If the caller isn't authorised by IAM
        """
        caller = self.caller
        if isinstance(caller, IamCaller):
            return caller
        raise NotIamCallerError("The caller isn't authorised by IAM")
