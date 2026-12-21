"""Tests for authorisation modes and their checks and directives in `pynamo.api.auth`."""

import pytest

from pynamo.api import (
    Cognito,
    CognitoUser,
    ForbiddenError,
    Iam,
    IamCaller,
    SchemaError,
    UserPoolNotAllowedError,
)
from pynamo.api.auth import AuthDirective, FieldAuth

_IAM = IamCaller(
    account_id="123",
    user_arn="arn:aws:sts::123:assumed-role/backend/session",
    username="session",
    source_ip=(),
    cognito_identity_pool_id=None,
    cognito_identity_id=None,
)

# Staff users and client owners may call, as may backend services over IAM
_AUTH = FieldAuth(
    (Cognito(pools=["staff"]), Cognito(pools=["client"], groups=["Owner"]), Iam())
)


def _user(pool: str | None, *groups: str) -> CognitoUser:
    """Create a user of the named pool, in the given groups."""
    return CognitoUser(
        sub="s1",
        username="ada",
        groups=groups,
        claims={},
        user_pool_id=f"eu-west-2_{pool or 'Unnamed'}",
        region="eu-west-2",
        pool=pool,
    )


# Checking callers


@pytest.mark.parametrize(
    "caller",
    [_user("staff"), _user("staff", "Owner"), _user("client", "Owner", "Other"), _IAM],
    ids=["staff", "staff-owner", "client-owner", "iam"],
)
def test_callers_allowed_by_a_mode(caller):
    _AUTH.check(caller, "Query.getSite")


def test_users_outside_a_pools_groups_are_forbidden():
    with pytest.raises(ForbiddenError, match="Query.getSite") as raised:
        _AUTH.check(_user("client", "SystemAdministrator"), "Query.getSite")

    # The pool is allowed, so the error isn't about the pool
    assert not isinstance(raised.value, UserPoolNotAllowedError)


def test_users_of_a_pool_no_mode_allows_get_a_pool_error():
    auth = FieldAuth((Cognito(pools=["staff"], groups=["Owner"]),))

    # A client Owner shares the group name, but not the pool
    with pytest.raises(UserPoolNotAllowedError, match="'client' user pool"):
        auth.check(_user("client", "Owner"), "Query.getSite")


def test_users_of_unnamed_pools_are_named_by_pool_id():
    auth = FieldAuth((Cognito(pools=["staff"]),))

    with pytest.raises(UserPoolNotAllowedError, match="eu-west-2_Unnamed"):
        auth.check(_user(None), "Query.getSite")


def test_cognito_without_pools_allows_every_pool():
    FieldAuth((Cognito(),)).check(_user(None), "Query.getSite")


@pytest.mark.parametrize("caller", [_IAM, None], ids=["iam", "api-key"])
def test_callers_of_other_modes_are_forbidden(caller):
    with pytest.raises(ForbiddenError):
        FieldAuth((Cognito(),)).check(caller, "Query.getSite")


def test_cognito_users_are_forbidden_from_iam_only_fields():
    with pytest.raises(ForbiddenError) as raised:
        FieldAuth((Iam(),)).check(_user("staff"), "Query.getSite")

    assert not isinstance(raised.value, UserPoolNotAllowedError)


def test_users_in_an_excluded_group_are_forbidden_naming_it():
    auth = FieldAuth((Cognito(groups=["Staff"], exclude_groups=["Client", "Owner"]),))

    # Being in an allowed group doesn't outweigh an excluded one
    with pytest.raises(ForbiddenError, match="members of Client$") as raised:
        auth.check(_user("shared", "Staff", "Client"), "Query.getSite")
    assert not isinstance(raised.value, UserPoolNotAllowedError)

    # A user in no excluded group is still allowed
    auth.check(_user("shared", "Staff"), "Query.getSite")


def test_exclude_groups_apply_without_allowed_groups():
    mode = Cognito(exclude_groups=["Client"])

    assert mode.allows(_user("shared"))
    assert not mode.allows(_user("shared", "Client"))


def test_users_outside_the_allowed_groups_are_told_which_are_allowed():
    auth = FieldAuth((Cognito(groups=["Staff"], exclude_groups=["Client"]),))

    # The user isn't admitted at all, so the excluded group isn't what refuses them
    with pytest.raises(ForbiddenError, match="only for members of Staff"):
        auth.check(_user("shared", "Client"), "Query.getSite")


def test_pool_names():
    assert _AUTH.pool_names == {"staff", "client"}


# Validating modes


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"pools": "staff"}, "collection of names"),
        ({"groups": "Owner"}, "collection of names"),
        ({"pools": []}, "at least one pool"),
        ({"groups": []}, "at least one group"),
        ({"exclude_groups": "Client"}, "collection of names"),
        ({"exclude_groups": []}, "at least one exclude_group"),
    ],
)
def test_invalid_cognito_modes_are_rejected(arguments, message):
    with pytest.raises(SchemaError, match=message):
        Cognito(**arguments)


@pytest.mark.parametrize(
    ("modes", "message"),
    [([], "at least one"), (["staff"], "Cognito or Iam")],
)
def test_invalid_mode_lists_are_rejected(modes, message):
    with pytest.raises(SchemaError, match=message):
        FieldAuth.of(modes)


def test_no_modes_is_none():
    assert FieldAuth.of(None) is None


# Directives


def test_field_directives_for_several_modes():
    assert _AUTH.field_directives(multi_auth=True) == [
        AuthDirective("aws_cognito_user_pools"),
        AuthDirective("aws_iam"),
    ]


def test_field_groups_are_the_union_when_every_cognito_mode_has_groups():
    auth = FieldAuth(
        (
            Cognito(pools=["staff"], groups=["SystemAdministrator"]),
            Cognito(pools=["client"], groups=["Owner", "SystemAdministrator"]),
        )
    )

    assert auth.field_directives(multi_auth=True) == [
        AuthDirective("aws_cognito_user_pools", ("Owner", "SystemAdministrator"))
    ]


@pytest.mark.parametrize(
    ("modes", "expected"),
    [
        ((Cognito(groups=["Owner"]),), [AuthDirective("aws_auth", ("Owner",))]),
        ((Cognito(),), []),
    ],
)
def test_field_directives_for_a_user_pool_alone(modes, expected):
    assert FieldAuth(modes).field_directives(multi_auth=False) == expected


@pytest.mark.parametrize(
    ("multi_auth", "expected"),
    [
        (True, [AuthDirective("aws_cognito_user_pools", ("Staff",))]),
        (False, [AuthDirective("aws_auth", ("Staff",))]),
    ],
)
def test_field_directives_leave_out_excluded_groups(multi_auth, expected):
    auth = FieldAuth((Cognito(groups=["Staff"], exclude_groups=["Client"]),))

    # AppSync can't refuse a group, so only the Lambda function checks exclusions
    assert auth.field_directives(multi_auth=multi_auth) == expected


def test_iam_needs_multi_auth():
    with pytest.raises(SchemaError, match="multi_auth"):
        _AUTH.field_directives(multi_auth=False)


def test_type_directives_leave_out_groups():
    assert _AUTH.type_directives == {"aws_cognito_user_pools", "aws_iam"}
