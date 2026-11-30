"""Restricting resolvers by the caller's Cognito user pool groups.

An AppSync API authorised by a Cognito user pool passes the caller's groups in each
event. Passing `groups` to `router.query()` or `router.mutation()` limits a field to the
members of any of those groups. The router checks this before the resolver runs, and
the printed schema carries the `@aws_auth` directive so AppSync checks it too:

- `myReports` is open to any signed-in user, and returns only their own reports.
- `allReports` is only for users in the `auditors` or `admins` groups.
- `deleteReport` is only for users in the `admins` group.

Callers in none of the allowed groups get pynamo's `ForbiddenError`, which AppSync
reports to the client with `ForbiddenError` as the `errorType`. Callers not signed in with
the user pool, such as API key callers, get `NotCognitoUserError`. A resolver only needs
a `CognitoUser` parameter when it uses the caller, as `myReports` does.

Reports are kept in memory so the example runs on its own; a real API would read them
with a `DynamoModel`. Run it with `uv run --extra graphql python examples/cognito_groups.py`
to see each caller's results.
"""

from typing import Any

import pydantic

from pynamo.api import AppSyncEvent, CognitoUser, Router

# Groups are checked in the Lambda unless `enforce_groups=False`, and by AppSync
# unless the schema is printed with `sdl(include_group_directives=False)`
router = Router()


class Report(pydantic.BaseModel):
    """An expense report, owned by the user who filed it."""

    report_id: str
    owner_sub: str
    total: float


# Reports by ID, standing in for a DynamoDB table
_REPORTS = {
    "r1": Report(report_id="r1", owner_sub="sub-ada", total=120.5),
    "r2": Report(report_id="r2", owner_sub="sub-grace", total=42.0),
}


@router.query()
def my_reports(user: CognitoUser) -> list[Report]:
    """List the caller's own reports; open to any signed-in user."""
    return [report for report in _REPORTS.values() if report.owner_sub == user.sub]


@router.query(groups=["auditors", "admins"])
def all_reports() -> list[Report]:
    """List every user's reports; only for auditors and admins."""
    return list(_REPORTS.values())


@router.mutation(groups=["admins"])
def delete_report(report_id: str) -> bool:
    """Delete a report by ID; only for admins."""
    return _REPORTS.pop(report_id, None) is not None


def lambda_handler(event: AppSyncEvent, context: object) -> Any:
    """The Lambda function AppSync invokes as the direct resolver of every field."""
    return router(event, context)


def _event(
    parent: str,
    field: str,
    sub: str,
    groups: list[str],
    arguments: dict[str, Any] | None = None,
) -> AppSyncEvent:
    """Create the event AppSync would send for a Cognito user calling a field."""
    return {
        "arguments": arguments or {},
        "identity": {
            "sub": sub,
            "issuer": "https://cognito-idp.eu-west-2.amazonaws.com/eu-west-2_Example",
            "username": sub.removeprefix("sub-"),
            "claims": {},
            "sourceIp": ["203.0.113.1"],
            "defaultAuthStrategy": "ALLOW",
            "groups": groups,
        },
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


def _call(description: str, event: AppSyncEvent) -> None:
    """Resolve an event and print its result, or the error AppSync would report."""
    try:
        result = lambda_handler(event, None)
    except PermissionError as error:
        result = f"{type(error).__name__}: {error}"
    print(f"{description:<40} -> {result}")


if __name__ == "__main__":
    print(router.sdl())

    # Ada is a plain user, Grace an auditor and Linus an admin
    _call("Ada lists her reports", _event("Query", "myReports", "sub-ada", []))
    _call("Ada lists all reports", _event("Query", "allReports", "sub-ada", []))
    _call(
        "Grace (auditor) lists all reports",
        _event("Query", "allReports", "sub-grace", ["auditors"]),
    )
    _call(
        "Grace (auditor) deletes r1",
        _event(
            "Mutation", "deleteReport", "sub-grace", ["auditors"], {"reportId": "r1"}
        ),
    )
    _call(
        "Linus (admin) deletes r1",
        _event("Mutation", "deleteReport", "sub-linus", ["admins"], {"reportId": "r1"}),
    )
