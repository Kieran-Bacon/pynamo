"""Authorising an API with two Cognito user pools and IAM.

The API has three authorisation modes: a staff user pool (the default mode), a client
user pool, and IAM for backend services. Each field lists the modes allowed to call it
with `auth=`, or takes a router's `default_auth`:

- The `staff` router's fields default to staff users. `deleteReport` is further limited
  to the staff pool's `SystemAdministrator` group.
- The `client` router's fields default to client users in the `Owner` group.
- `reportTotal` on the main router is only for backend services, over IAM.

Both pools have a `SystemAdministrator` group, and AppSync's group directives match
group names in either pool. pynamo therefore checks the caller's pool in the Lambda
function, and refuses a client `SystemAdministrator` on staff fields with
`UserPoolNotAllowedError`. Other refused callers get `ForbiddenError`. AppSync reports
either to the client with the class name as the `errorType`.

The router is configured with each pool's ID, which the app reads from the environment.
Printing the schema only needs the pool names, so placeholders stand in here. Reports
are kept in memory so the example runs on its own; a real API would read them with a
`DynamoModel`. Run it with `uv run --extra graphql python examples/auth.py`.
"""

import os
from typing import Any

import pydantic

from pynamo.api import AppSyncEvent, Caller, Cognito, CognitoUser, Iam, Router


class Report(pydantic.BaseModel):
    """An expense report.

    Attributes:
        report_id: The report's ID
        owner_sub: The `sub` of the client user who filed it
        total: The report's total, in pounds
    """

    report_id: str
    owner_sub: str
    total: float


# Reports by ID, standing in for a DynamoDB table
_REPORTS = {
    "r1": Report(report_id="r1", owner_sub="sub-ada", total=120.5),
    "r2": Report(report_id="r2", owner_sub="sub-grace", total=42.0),
}

# Staff fields: any staff user, unless a field says otherwise
staff = Router(default_auth=[Cognito(pools=["staff"])])


@staff.query()
def all_reports() -> list[Report]:
    """List every client's reports."""
    return list(_REPORTS.values())


@staff.mutation(auth=[Cognito(pools=["staff"], groups=["SystemAdministrator"])])
def delete_report(report_id: str) -> bool:
    """Delete a report.

    Args:
        report_id: The ID of the report to delete
    """
    return _REPORTS.pop(report_id, None) is not None


# Client fields: client users in the Owner group
client = Router(default_auth=[Cognito(pools=["client"], groups=["Owner"])])


@client.query()
def my_reports(user: CognitoUser) -> list[Report]:
    """List the calling client's own reports."""
    return [report for report in _REPORTS.values() if report.owner_sub == user.sub]


# The Lambda handler's router, which knows each pool's ID
router = Router(
    user_pools={
        "staff": os.environ.get("STAFF_USER_POOL_ID", "eu-west-2_Staff"),
        "client": os.environ.get("CLIENT_USER_POOL_ID", "eu-west-2_Client"),
    },
    multi_auth=True,
)
router.include_router(staff)
router.include_router(client)


@router.query(auth=[Iam()])
def report_total(caller: Caller) -> float:
    """Add up every report, for backend services."""
    print(f"  (called by {type(caller).__name__})")
    return sum(report.total for report in _REPORTS.values())


def lambda_handler(event: AppSyncEvent, context: object) -> Any:
    """The Lambda function AppSync invokes as the direct resolver of every field."""
    return router(event, context)


def _event(
    parent: str,
    field: str,
    identity: Any,
    arguments: dict[str, Any] | None = None,
) -> AppSyncEvent:
    """Create the event AppSync would send for a caller calling a field."""
    return {
        "arguments": arguments or {},
        "identity": identity,
        "source": None,
        "request": {"headers": {}},
        "info": {
            "parentTypeName": parent,
            "fieldName": field,
            "variables": {},
            "selectionSetList": ["reportId", "total"],
            "selectionSetGraphQL": "",
        },
        "prev": None,
        "stash": {},
    }


def _user(pool_id: str, sub: str, *groups: str) -> dict[str, Any]:
    """Create the identity of a user of a Cognito user pool, in the given groups."""
    return {
        "sub": sub,
        "issuer": f"https://cognito-idp.eu-west-2.amazonaws.com/{pool_id}",
        "username": sub.removeprefix("sub-"),
        "claims": {},
        "sourceIp": ["203.0.113.1"],
        "defaultAuthStrategy": "ALLOW",
        "groups": list(groups),
    }


_SERVICE = {
    "accountId": "123456789012",
    "cognitoIdentityPoolId": None,
    "cognitoIdentityId": None,
    "sourceIp": ["10.0.0.1"],
    "username": "AROAEXAMPLE:report-job",
    "userArn": "arn:aws:sts::123456789012:assumed-role/reports/report-job",
    "cognitoIdentityAuthType": None,
    "cognitoIdentityAuthProvider": None,
}


def _call(description: str, event: AppSyncEvent) -> None:
    """Resolve an event and print its result, or the error AppSync would report."""
    try:
        result = lambda_handler(event, None)
    except PermissionError as error:
        result = f"{type(error).__name__}: {error}"
    print(f"{description:<45} -> {result}")


if __name__ == "__main__":
    print(router.sdl())
    print()

    pools = router.user_pools.ids
    ada = _user(pools["client"], "sub-ada", "Owner", "SystemAdministrator")
    grace = _user(pools["staff"], "sub-grace")
    linus = _user(pools["staff"], "sub-linus", "SystemAdministrator")

    _call("Ada (client Owner) lists her reports", _event("Query", "myReports", ada))
    _call("Ada (client admin) lists all reports", _event("Query", "allReports", ada))
    _call("Grace (staff) lists all reports", _event("Query", "allReports", grace))
    _call("Grace (staff) lists her client reports", _event("Query", "myReports", grace))
    delete = {"reportId": "r1"}
    _call("Grace (staff) deletes r1", _event("Mutation", "deleteReport", grace, delete))
    _call(
        "Linus (staff admin) deletes r1",
        _event("Mutation", "deleteReport", linus, delete),
    )
    _call("A backend service totals reports", _event("Query", "reportTotal", _SERVICE))
    _call("Grace (staff) totals reports", _event("Query", "reportTotal", grace))
