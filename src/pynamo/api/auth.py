"""Who may call a field: its authorisation modes, checked in the Lambda and by AppSync.

A field lists the modes that may call it, any one of which is enough:

    @router.query(auth=[
        Cognito(pools=["staff"]),
        Cognito(pools=["client"], groups=["Owner"]),
        Iam(),
    ])

`Cognito` allows users of the named user pools (all of them if none are named), and
only those in at least one of its groups if it names any, and in none of its
`exclude_groups`. `Iam` allows callers signing requests with AWS IAM.

`FieldAuth` holds a field's modes. It checks a caller against them before the resolver
runs, and gives the AppSync directives enforcing them in the schema. AppSync's group
directive matches group names in any user pool and can't refuse a group, so the user
pool and excluded groups are only checked in the Lambda function.
"""

from collections.abc import Collection
from dataclasses import dataclass
from typing import NamedTuple

from .callers import Caller, CognitoUser, IamCaller
from .exceptions import ForbiddenError, SchemaError, UserPoolNotAllowedError


def _names(kind: str, names: Collection[str] | None) -> frozenset[str] | None:
    """Check a collection of pool or group names, and freeze it.

    Raises:
        SchemaError: If `names` is a single string or empty
    """
    if names is None:
        return None
    # A lone string would be read as a collection of one-letter names
    if isinstance(names, str):
        raise SchemaError(f"{kind} must be a collection of names, not {names!r}")
    # An empty collection would allow no one, which is never intended
    if not names:
        raise SchemaError(f"{kind} must name at least one {kind[:-1]}")
    return frozenset(names)


@dataclass(frozen=True)
class Cognito:
    """Allows users signed in with a Cognito user pool.

    AppSync's group directive can't refuse a group, so `exclude_groups` is only checked
    in the Lambda function and is left out of the schema's directives.

    Attributes:
        pools: The names of the user pools allowed, as given to the router's
            `user_pools`; None allows every pool
        groups: The groups allowed, of which the user must be in at least one; None
            allows every user of the pools
        exclude_groups: The groups refused, even to a user in an allowed group; None
            refuses no group
    """

    pools: Collection[str] | None = None
    groups: Collection[str] | None = None
    exclude_groups: Collection[str] | None = None

    def __post_init__(self) -> None:
        """Check and freeze the pool and group names.

        Raises:
            SchemaError: If any is a single string or empty
        """
        object.__setattr__(self, "pools", _names("pools", self.pools))
        object.__setattr__(self, "groups", _names("groups", self.groups))
        object.__setattr__(
            self, "exclude_groups", _names("exclude_groups", self.exclude_groups)
        )

    def _admits(self, caller: CognitoUser) -> bool:
        """Whether the user is of an allowed pool and in an allowed group."""
        # Pools and groups left as None don't limit the users allowed
        in_pool = self.pools is None or caller.pool in self.pools
        in_group = self.groups is None or not set(self.groups).isdisjoint(caller.groups)
        return in_pool and in_group

    def excluded_groups_of(self, caller: CognitoUser) -> frozenset[str]:
        """The excluded groups refusing a user that the pools and groups admit."""
        if self.exclude_groups is not None and self._admits(caller):
            return frozenset(self.exclude_groups).intersection(caller.groups)
        return frozenset()

    def allows(self, caller: Caller | None) -> bool:
        """Whether the caller is a user of an allowed pool, in an allowed group and in
        no excluded group."""
        if isinstance(caller, CognitoUser):
            return self._admits(caller) and not self.excluded_groups_of(caller)
        return False


@dataclass(frozen=True)
class Iam:
    """Allows callers signing their requests with AWS IAM, such as backend services."""


type AuthMode = Cognito | Iam
"""A way a caller may be allowed to use a field."""


class AuthDirective(NamedTuple):
    """An AppSync authorisation directive, as printed on a field or type.

    Attributes:
        name: The directive's name, without the `@`
        groups: The `cognito_groups` argument's values, or None for no argument
    """

    name: str
    groups: tuple[str, ...] | None = None


@dataclass(frozen=True)
class FieldAuth:
    """The authorisation modes allowed to call a field, any one of which is enough.

    Attributes:
        modes: The modes allowed
    """

    modes: tuple[AuthMode, ...]

    @classmethod
    def of(cls, modes: Collection[AuthMode] | None) -> FieldAuth | None:
        """Gather the modes given to a decorator or router, keeping None as None.

        Raises:
            SchemaError: If `modes` is empty, or holds something other than modes
        """
        if modes is None:
            return None
        # An empty collection would allow no one, which is never intended
        if not modes:
            raise SchemaError("auth must list at least one authorisation mode")
        for mode in modes:
            if not isinstance(mode, Cognito | Iam):
                raise SchemaError(f"auth must list Cognito or Iam modes, not {mode!r}")
        return cls(tuple(modes))

    @property
    def pool_names(self) -> frozenset[str]:
        """The names of every user pool the modes name."""
        return frozenset(
            pool
            for mode in self.modes
            if isinstance(mode, Cognito) and mode.pools is not None
            for pool in mode.pools
        )

    def check(self, caller: Caller | None, field: str) -> None:
        """Check the caller is allowed to use the field by at least one mode.

        Args:
            caller: The caller, or None if they're neither a Cognito user nor IAM
            field: The field's name, such as `Query.getSite`, for the error message

        Raises:
            UserPoolNotAllowedError: If the caller is a user of a pool no mode allows
            ForbiddenError: If the caller isn't allowed for any other reason, naming
                the excluded groups they're in when those are what refuse them
        """
        for mode in self.modes:
            # IAM callers are only told apart by mode, Cognito users also by pool and group
            if isinstance(mode, Iam) and isinstance(caller, IamCaller):
                return
            if isinstance(mode, Cognito) and mode.allows(caller):
                return

        cognito = [mode for mode in self.modes if isinstance(mode, Cognito)]
        if isinstance(caller, CognitoUser) and cognito:
            in_pool = [
                mode
                for mode in cognito
                if mode.pools is None or caller.pool in mode.pools
            ]
            # Say when the pool is at fault, as its groups may share names with others
            if not in_pool:
                pool = caller.pool or caller.user_pool_id
                raise UserPoolNotAllowedError(
                    f"{field} isn't available to users of the {pool!r} user pool"
                )
            # Say when an excluded group is at fault, as the user is in an allowed one
            excluded = sorted(
                {group for mode in in_pool for group in mode.excluded_groups_of(caller)}
            )
            if excluded:
                raise ForbiddenError(
                    f"{field} isn't available to members of {', '.join(excluded)}"
                )
            # Every mode allowing the pool limits its groups, or the user was allowed
            groups = sorted({group for mode in in_pool for group in mode.groups or ()})
            raise ForbiddenError(f"{field} is only for members of {', '.join(groups)}")
        raise ForbiddenError(f"{field} isn't available to this caller")

    def field_directives(self, multi_auth: bool) -> list[AuthDirective]:
        """The directives enforcing the modes on a `Query` or `Mutation` field.

        Args:
            multi_auth: Whether the API has authorisation modes besides its Cognito user
                pool; otherwise only `@aws_auth` is allowed, and only when there are
                groups

        Raises:
            SchemaError: If an `Iam` mode is used without `multi_auth`
        """
        cognito = [mode for mode in self.modes if isinstance(mode, Cognito)]
        directives = []
        if cognito:
            # AppSync can't limit groups per pool, so a field allows every mode's groups
            groups = None
            if all(mode.groups is not None for mode in cognito):
                groups = tuple(
                    sorted({g for mode in cognito for g in mode.groups or ()})
                )
            if multi_auth:
                directives.append(AuthDirective("aws_cognito_user_pools", groups))
            elif groups is not None:
                directives.append(AuthDirective("aws_auth", groups))

        if any(isinstance(mode, Iam) for mode in self.modes):
            if not multi_auth:
                raise SchemaError("Iam needs a router created with multi_auth=True")
            directives.append(AuthDirective("aws_iam"))
        return directives

    @property
    def type_directives(self) -> frozenset[str]:
        """The directive names the types this field returns need, without groups.

        Groups aren't repeated on types: the field's own directive already limits who
        reaches them.
        """
        names = set()
        for mode in self.modes:
            names.add(
                "aws_cognito_user_pools" if isinstance(mode, Cognito) else "aws_iam"
            )
        return frozenset(names)
