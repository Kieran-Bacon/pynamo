"""Tests for the Cognito user and their devices in `pynamo.api.cognito`."""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from mypy_boto3_cognito_idp.type_defs import DeviceTypeTypeDef

from pynamo.api import (
    AppSyncEvent,
    CognitoDevice,
    CognitoUser,
    DeviceNotFoundError,
    NotCognitoUserError,
    cognito,
)

_POOL = "eu-west-2_Pool"
_REGION = "eu-west-2"
_CREATED = datetime(2026, 1, 2, tzinfo=UTC)


def _event(identity: Any) -> AppSyncEvent:
    """Create an AppSync event with the given caller identity."""
    return {
        "arguments": {},
        "identity": identity,
        "source": None,
        "request": {"headers": {}},
        "info": {
            "parentTypeName": "Query",
            "fieldName": "me",
            "variables": {},
            "selectionSetList": [],
            "selectionSetGraphQL": "",
        },
        "prev": None,
        "stash": {},
    }


def _cognito_identity(groups: list[str] | None = None) -> dict[str, Any]:
    """Create the identity of a Cognito user pool caller."""
    return {
        "sub": "s1",
        "issuer": f"https://cognito-idp.{_REGION}.amazonaws.com/{_POOL}",
        "username": "ada",
        "claims": {"email": "ada@example.com"},
        "sourceIp": ["1.2.3.4"],
        "defaultAuthStrategy": "ALLOW",
        "groups": groups,
    }


@pytest.fixture
def user() -> CognitoUser:
    """A Cognito user in the test pool."""
    return CognitoUser.from_event(_event(_cognito_identity()))


@pytest.fixture
def stubber(monkeypatch) -> Iterator[Stubber]:
    """Stub the Cognito client used for the test pool's region."""
    client = boto3.client(
        "cognito-idp",
        region_name=_REGION,
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    monkeypatch.setitem(cognito._clients, _REGION, client)
    with Stubber(client) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def _device(key: str, **attributes: str) -> DeviceTypeTypeDef:
    """Create a device as `AdminListDevices` lists it."""
    return {
        "DeviceKey": key,
        "DeviceAttributes": [{"Name": n, "Value": v} for n, v in attributes.items()],
        "DeviceCreateDate": _CREATED,
    }


# Building the user


def test_user_is_built_from_a_cognito_identity():
    user = CognitoUser.from_event(_event(_cognito_identity(["admins"])))

    assert user.sub == "s1"
    assert user.username == "ada"
    assert user.groups == ("admins",)
    assert user.claims == {"email": "ada@example.com"}
    assert user.user_pool_id == _POOL
    assert user.region == _REGION


def test_user_without_groups_has_none(user):
    assert user.groups == ()


@pytest.mark.parametrize(
    "identity",
    [
        None,
        {"sub": "s1", "issuer": "https://idp.example.com", "claims": {}},
        {"accountId": "123", "username": "role", "userArn": "arn"},
        {"resolverContext": {}},
    ],
    ids=["api-key", "oidc", "iam", "lambda"],
)
def test_other_callers_are_not_cognito_users(identity):
    with pytest.raises(NotCognitoUserError):
        CognitoUser.from_event(_event(identity))


# Devices


def test_devices_follow_every_page(stubber):
    expected = {"UserPoolId": _POOL, "Username": "ada", "Limit": 60}
    stubber.add_response(
        "admin_list_devices",
        {"Devices": [_device("k1", device_name="Phone")], "PaginationToken": "t1"},
        expected,
    )
    stubber.add_response(
        "admin_list_devices",
        {"Devices": [_device("k2")]},
        {**expected, "PaginationToken": "t1"},
    )

    devices = CognitoDevice.get_all(_POOL, "ada")

    assert list(devices) == ["k1", "k2"]
    assert all(key == device.key for key, device in devices.items())
    assert devices["k1"].name == "Phone"
    assert devices["k1"].created == _CREATED
    assert devices["k2"].name is None
    assert all(device.username == "ada" for device in devices.values())
    assert all(device.user_pool_id == _POOL for device in devices.values())


def test_device_is_fetched_by_key(stubber):
    stubber.add_response(
        "admin_get_device",
        {"Device": _device("k1", device_name="Phone")},
        {"UserPoolId": _POOL, "Username": "ada", "DeviceKey": "k1"},
    )

    device = CognitoDevice.get(_POOL, "ada", "k1")

    assert device.key == "k1"
    assert device.name == "Phone"
    assert device.username == "ada"
    assert device.user_pool_id == _POOL


def test_unknown_device_raises_with_cognitos_error(stubber):
    stubber.add_client_error(
        "admin_get_device",
        service_error_code="ResourceNotFoundException",
        expected_params={"UserPoolId": _POOL, "Username": "ada", "DeviceKey": "k9"},
    )

    with pytest.raises(DeviceNotFoundError) as raised:
        CognitoDevice.get(_POOL, "ada", "k9")

    assert str(raised.value) == "No device [k9] was found for the user [ada]"
    assert isinstance(raised.value.__cause__, ClientError)
    assert (
        raised.value.__cause__.response["Error"]["Code"] == "ResourceNotFoundException"
    )


def test_user_lists_their_devices(user, stubber):
    stubber.add_response(
        "admin_list_devices",
        {"Devices": [_device("k1")]},
        {"UserPoolId": _POOL, "Username": "ada", "Limit": 60},
    )

    assert list(user.devices()) == ["k1"]


def test_user_gets_one_of_their_devices(user, stubber):
    stubber.add_response(
        "admin_get_device",
        {"Device": _device("k1")},
        {"UserPoolId": _POOL, "Username": "ada", "DeviceKey": "k1"},
    )

    assert user.device("k1").key == "k1"


def test_device_is_forgotten(stubber):
    stubber.add_response(
        "admin_forget_device",
        {},
        {"UserPoolId": _POOL, "Username": "ada", "DeviceKey": "k1"},
    )

    CognitoDevice.from_response(_POOL, "ada", _device("k1")).forget()


@pytest.mark.parametrize(
    ("remembered", "status"),
    [(True, "remembered"), (False, "not_remembered")],
)
def test_device_remembered_status_is_set(stubber, remembered, status):
    stubber.add_response(
        "admin_update_device_status",
        {},
        {
            "UserPoolId": _POOL,
            "Username": "ada",
            "DeviceKey": "k1",
            "DeviceRememberedStatus": status,
        },
    )
    device = CognitoDevice.from_response(_POOL, "ada", _device("k1"))

    device.set_remembered(remembered)

    assert device.remembered is remembered
