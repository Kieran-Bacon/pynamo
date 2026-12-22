"""Tests for identifying the caller from an event in `pynamo.api.callers`."""

from typing import Any

import pytest

from pynamo.api import (
    AppSyncEvent,
    CognitoUser,
    IamCaller,
    NotCognitoUserError,
    NotIamCallerError,
    UnsupportedCallerError,
    UnsupportedError,
)
from pynamo.api.callers import Request
from pynamo.api.cognito import UserPools

_POOLS = UserPools({"staff": "eu-west-2_Staff", "client": "eu-west-2_Client"})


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


def _cognito_identity(pool_id: str) -> dict[str, Any]:
    """Create the identity of a user of the given Cognito user pool."""
    return {
        "sub": "s1",
        "issuer": f"https://cognito-idp.eu-west-2.amazonaws.com/{pool_id}",
        "username": "ada",
        "claims": {},
        "sourceIp": [],
        "defaultAuthStrategy": "ALLOW",
        "groups": ["Owner"],
    }


_IAM_IDENTITY = {
    "accountId": "123",
    "cognitoIdentityPoolId": None,
    "cognitoIdentityId": None,
    "sourceIp": ["10.0.0.1"],
    "username": "AROA:session",
    "userArn": "arn:aws:sts::123:assumed-role/backend/session",
    "cognitoIdentityAuthType": None,
    "cognitoIdentityAuthProvider": None,
}


def test_user_pools_name_pools_by_id():
    assert _POOLS.names == {"eu-west-2_Staff": "staff", "eu-west-2_Client": "client"}


def test_user_pools_must_have_distinct_ids():
    with pytest.raises(ValueError, match="own pool ID"):
        UserPools({"staff": "eu-west-2_Same", "client": "eu-west-2_Same"})


@pytest.mark.parametrize(
    ("pool_id", "pool"),
    [("eu-west-2_Client", "client"), ("eu-west-2_Other", None)],
)
def test_cognito_users_are_named_by_pool(pool_id, pool):
    caller = Request(_event(_cognito_identity(pool_id)), _POOLS).caller

    assert isinstance(caller, CognitoUser)
    assert caller.pool == pool
    assert caller.user_pool_id == pool_id


def test_iam_callers_are_built_from_their_identity():
    caller = Request(_event(_IAM_IDENTITY), _POOLS).caller

    assert caller == IamCaller(
        account_id="123",
        user_arn="arn:aws:sts::123:assumed-role/backend/session",
        username="AROA:session",
        source_ip=("10.0.0.1",),
        cognito_identity_pool_id=None,
        cognito_identity_id=None,
    )


@pytest.mark.parametrize(
    "identity",
    [None, {"sub": "s1", "issuer": "https://idp.example.com", "claims": {}}],
    ids=["api-key", "oidc"],
)
def test_other_callers_are_none(identity):
    assert Request(_event(identity), _POOLS).caller is None


def test_required_callers_raise_typed_errors():
    cognito = Request(_event(_cognito_identity("eu-west-2_Staff")), _POOLS)
    iam = Request(_event(_IAM_IDENTITY), _POOLS)
    api_key = Request(_event(None), _POOLS)

    assert cognito.require_caller() is cognito.require_cognito_user()
    assert iam.require_caller() is iam.require_iam_caller()
    with pytest.raises(NotIamCallerError):
        cognito.require_iam_caller()
    with pytest.raises(NotCognitoUserError):
        iam.require_cognito_user()
    with pytest.raises(UnsupportedCallerError):
        api_key.require_caller()


def test_unsupported_caller_is_an_unsupported_permission_error():
    api_key = Request(_event(None), _POOLS)

    # It can be caught as either an unsupported action or a permission failure
    with pytest.raises(UnsupportedError):
        api_key.require_caller()
    with pytest.raises(PermissionError):
        api_key.require_caller()


def test_iam_caller_requires_an_iam_identity():
    with pytest.raises(NotIamCallerError):
        IamCaller.from_event(_event(_cognito_identity("eu-west-2_Staff")))


def test_records_attach_to_the_cognito_user_passed_on():
    request = Request(_event(_cognito_identity("eu-west-2_Staff")), _POOLS)
    request.attach_record("record")

    assert request.require_cognito_user(str).record == "record"
    # The cached caller is left as built, without the record
    assert isinstance(request.caller, CognitoUser) and request.caller.record is None


def test_only_cognito_users_carry_records():
    request = Request(_event(_IAM_IDENTITY), _POOLS)

    with pytest.raises(NotCognitoUserError, match="carry a record"):
        request.attach_record("record")
