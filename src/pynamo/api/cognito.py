"""The Cognito user pool user calling an API, and the devices the pool tracks for them.

A resolver parameter annotated `CognitoUser` is passed the caller, built from the event's
identity, instead of being a GraphQL argument. Callers not signed in with a Cognito user
pool raise `NotCognitoUserError`. Router middleware may attach the caller's own record,
such as their row in a table, which a resolver asking for `CognitoUser[Staff]` reads as
`user.record`. `UserPools` names the pools an API accepts, so a user's
pool can be told apart by name rather than ID.

Devices are managed with Cognito's admin APIs, as AppSync doesn't reliably pass the
user's access token. The Lambda function therefore needs the matching IAM permissions
on the pool: `cognito-idp:AdminListDevices`, `cognito-idp:AdminGetDevice`,
`cognito-idp:AdminForgetDevice` and `cognito-idp:AdminUpdateDeviceStatus`.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Self, cast

import boto3
from mypy_boto3_cognito_idp import CognitoIdentityProviderClient
from mypy_boto3_cognito_idp.type_defs import (
    AdminListDevicesRequestTypeDef,
    DeviceTypeTypeDef,
)

from .errors import DeviceNotFoundError, NotCognitoUserError
from .events import AppSyncEvent, CognitoIdentity

log = logging.getLogger(__name__)

_clients: dict[str, CognitoIdentityProviderClient] = {}
"""A Cognito client per region, kept between invocations of a warm Lambda function."""

_PAGE_SIZE = 60
"""The most devices `AdminListDevices` returns in one response."""

_NAME = "device_name"
"""The device attribute holding the name the client gave the device."""

_REMEMBERED = "dev:device_remembered_status"
"""The device attribute holding whether the device is remembered."""


class UserPools:
    """The Cognito user pools an API accepts, each under a name of the app's choosing.

    Attributes:
        ids: Each pool's ID, by name
        names: Each pool's name, by ID, as callers only carry the ID
    """

    def __init__(self, ids: Mapping[str, str] | None = None) -> None:
        """Name the pools an API accepts.

        Args:
            ids: Each pool's ID by name, e.g. `{"staff": "eu-west-2_AbC"}`

        Raises:
            ValueError: If two names share a pool ID
        """
        self.ids = dict(ids or {})
        self.names = {pool_id: name for name, pool_id in self.ids.items()}
        # A shared ID would make a user's pool name ambiguous
        if len(self.names) < len(self.ids):
            raise ValueError("Each user pool name must have its own pool ID")


def _client(region: str) -> CognitoIdentityProviderClient:
    """Get the Cognito client for a region, creating it on first use."""
    # Creating a client is slow, so each region's is made once and reused
    if region not in _clients:
        _clients[region] = boto3.client("cognito-idp", region_name=region)
    return _clients[region]


@dataclass
class CognitoDevice:
    """A device a Cognito user has signed in on, tracked by their user pool.

    Device tracking must be turned on for the user pool, otherwise users have none.

    Attributes:
        user: The user the device belongs to
        key: The device's key, unique within the user pool
        attributes: The device's attributes, such as `device_name`, by name
        created: When the pool started tracking the device
        last_modified: When the device was last changed
        last_authenticated: When the user last signed in on the device
    """

    user: CognitoUser
    key: str
    attributes: dict[str, str]
    created: datetime | None
    last_modified: datetime | None
    last_authenticated: datetime | None

    @classmethod
    def from_response(cls, user: CognitoUser, device: DeviceTypeTypeDef) -> Self:
        """Build a device from one returned by Cognito's `AdminListDevices` or `AdminGetDevice`."""
        # Attributes arrive as name and value pairs, and a value may be left out
        attributes = {
            attribute["Name"]: attribute.get("Value", "")
            for attribute in device.get("DeviceAttributes", [])
        }
        return cls(
            user=user,
            key=device.get("DeviceKey", ""),
            attributes=attributes,
            created=device.get("DeviceCreateDate"),
            last_modified=device.get("DeviceLastModifiedDate"),
            last_authenticated=device.get("DeviceLastAuthenticatedDate"),
        )

    @property
    def name(self) -> str | None:
        """The name the client gave the device, if it gave one."""
        name = self.attributes.get(_NAME)
        return name or None

    @property
    def remembered(self) -> bool:
        """Whether the device is remembered, so it can skip MFA if the pool allows."""
        status = self.attributes.get(_REMEMBERED)
        return status == "remembered"

    def forget(self) -> None:
        """Stop tracking the device, so the next sign-in on it is as a new device."""
        log.info("Forgetting device %s of user %s", self.key, self.user.sub)
        _client(self.user.region).admin_forget_device(
            UserPoolId=self.user.user_pool_id,
            Username=self.user.username,
            DeviceKey=self.key,
        )

    def set_remembered(self, remembered: bool) -> None:
        """Mark the device as remembered or not remembered.

        Args:
            remembered: Whether the device should be remembered
        """
        status = "remembered" if remembered else "not_remembered"
        log.info("Marking device %s of user %s %s", self.key, self.user.sub, status)
        _client(self.user.region).admin_update_device_status(
            UserPoolId=self.user.user_pool_id,
            Username=self.user.username,
            DeviceKey=self.key,
            DeviceRememberedStatus=status,
        )
        # Keep the attribute in step with the status just written
        self.attributes[_REMEMBERED] = status


@dataclass(frozen=True)
class CognitoUser[R = object]:
    """The caller of an API authorised by a Cognito user pool.

    `R` is the type of the record router middleware attached to the user, read as
    `record`; a resolver asking for `CognitoUser[R]` is only passed a user carrying one.

    Attributes:
        sub: The user's unique, unchanging ID
        username: The user's username in the pool
        groups: The pool groups the user is in
        claims: The claims of the token the user called the API with
        user_pool_id: The ID of the user pool the user is in
        region: The AWS region of the user pool
        pool: The name the router gives the user pool, or None if it isn't named
        _record: The record middleware attached to the user, or None
    """

    sub: str
    username: str
    groups: tuple[str, ...]
    claims: dict[str, Any]
    user_pool_id: str
    region: str
    pool: str | None = None
    _record: object = field(default=None, repr=False, compare=False)

    @classmethod
    def from_event(
        cls, event: AppSyncEvent, user_pools: UserPools | None = None
    ) -> Self:
        """Build the user calling the API from an AppSync event's identity.

        Args:
            event: The event AppSync invoked the function with
            user_pools: The pools the API accepts, which name the user's pool

        Raises:
            NotCognitoUserError: If the caller isn't signed in with a Cognito user pool
        """
        identity = event["identity"]
        # Of the identities, only a Cognito user pool's has both an issuer and a username
        if identity is not None and "issuer" in identity and "username" in identity:
            # Type checkers can't narrow the union of identities by its keys
            cognito_identity = cast(CognitoIdentity, identity)
            # The issuer ends in the pool ID, which starts with the pool's region
            user_pool_id = cognito_identity["issuer"].rsplit("/", 1)[-1]
            return cls(
                sub=cognito_identity["sub"],
                username=cognito_identity["username"],
                groups=tuple(cognito_identity["groups"] or ()),
                claims=cognito_identity["claims"],
                user_pool_id=user_pool_id,
                region=user_pool_id.split("_", 1)[0],
                pool=user_pools.names.get(user_pool_id) if user_pools else None,
            )
        raise NotCognitoUserError("The caller isn't signed in with a Cognito user pool")

    @property
    def record(self) -> R:
        """The record middleware attached to the user, of the type the resolver named.

        A resolver asking for `CognitoUser[R]` is only passed a user carrying an `R`;
        for a plain `CognitoUser` it may be None.
        """
        # The router checked the record against `R` before passing the user on
        record = cast(R, self._record)
        return record

    def devices(self) -> dict[str, CognitoDevice]:
        """Get the devices the user pool tracks for the user, by device key, across every page."""
        client = _client(self.region)
        request: AdminListDevicesRequestTypeDef = {
            "UserPoolId": self.user_pool_id,
            "Username": self.username,
            "Limit": _PAGE_SIZE,
        }
        devices: dict[str, CognitoDevice] = {}
        while True:
            response = client.admin_list_devices(**request)
            # Index each device by its key, which Cognito keeps unique per user
            for listed in response["Devices"]:
                device = CognitoDevice.from_response(self, listed)
                devices[device.key] = device
            # A pagination token means there are more devices to fetch
            if "PaginationToken" in response:
                request["PaginationToken"] = response["PaginationToken"]
            else:
                return devices

    def device(self, key: str) -> CognitoDevice:
        """Get one device the user pool tracks for the user, without listing the rest.

        Args:
            key: The device's key

        Raises:
            DeviceNotFoundError: If Cognito finds no device with that key for the user,
                or no user pool with the user's pool ID
        """
        client = _client(self.region)
        try:
            response = client.admin_get_device(
                UserPoolId=self.user_pool_id,
                Username=self.username,
                DeviceKey=key,
            )
        except client.exceptions.ResourceNotFoundException as error:
            # Keep Cognito's error as the cause, as it says which resource was missing
            raise DeviceNotFoundError(
                f"No device [{key}] was found for the user [{self.sub}]"
            ) from error
        return CognitoDevice.from_response(self, response["Device"])
