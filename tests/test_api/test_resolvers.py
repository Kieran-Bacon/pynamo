"""Tests for reading a resolver's arguments and return type in `pynamo.api.resolvers`."""

from typing import Annotated

import pytest

from pynamo.api import AppSyncEvent, CognitoUser, SchemaError
from pynamo.api.resolvers import Argument, Resolver


def test_parameters_become_arguments():
    def search(text: str, *, limit: int = 10) -> list[str]:
        raise NotImplementedError

    resolver = Resolver(search, "Query", "search")
    assert resolver.arguments == {
        "text": Argument(str, False),
        "limit": Argument(int, True),
    }


def test_annotated_metadata_is_kept():
    def search(text: Annotated[str, "metadata"]) -> str:
        raise NotImplementedError

    resolver = Resolver(search, "Query", "search")
    assert resolver.arguments["text"].annotation == Annotated[str, "metadata"]


def test_annotations_can_reference_later_classes():
    def latest() -> Later:
        raise NotImplementedError

    class Later:
        pass

    assert Resolver(latest, "Query", "latest").return_annotation is Later


def test_arguments_need_annotations():
    def untyped(user_id) -> str:
        raise NotImplementedError

    with pytest.raises(SchemaError, match="'user_id' has no type annotation"):
        _ = Resolver(untyped, "Query", "untyped").arguments


def test_arguments_must_be_passable_by_keyword():
    def variadic(*names: str) -> str:
        raise NotImplementedError

    with pytest.raises(SchemaError, match="must be passable by keyword"):
        _ = Resolver(variadic, "Query", "variadic").arguments


def test_undefined_names_are_reported():
    # The undefined name is deliberate, so the linters are told to ignore it
    def broken() -> Missing:  # noqa: F821  # ty: ignore[unresolved-reference]
        raise NotImplementedError

    with pytest.raises(SchemaError, match="can't be resolved"):
        _ = Resolver(broken, "Query", "broken").return_annotation


def test_injected_parameters_are_not_arguments():
    def me(event: AppSyncEvent, user: CognitoUser, verbose: bool = False) -> str:
        raise NotImplementedError

    resolver = Resolver(me, "Query", "me")
    assert set(resolver.injected) == {"event", "user"}
    assert list(resolver.arguments) == ["verbose"]


def test_no_injected_parameters():
    def ping() -> str:
        raise NotImplementedError

    assert Resolver(ping, "Query", "ping").injected == {}


@pytest.mark.parametrize("injected_type", [AppSyncEvent, CognitoUser])
def test_only_one_parameter_per_injected_type(injected_type):
    def twice(first, second) -> str:
        raise NotImplementedError

    twice.__annotations__.update(first=injected_type, second=injected_type)
    with pytest.raises(
        SchemaError, match=f"more than one {injected_type.__name__} parameter"
    ):
        _ = Resolver(twice, "Query", "twice").injected


def test_return_annotation_is_required():
    def missing(user_id: str):
        raise NotImplementedError

    with pytest.raises(SchemaError, match="must annotate the type it returns"):
        _ = Resolver(missing, "Query", "missing").return_annotation


def test_none_is_not_a_return_type():
    def nothing() -> None:
        raise NotImplementedError

    with pytest.raises(SchemaError, match="must annotate the type it returns"):
        _ = Resolver(nothing, "Query", "nothing").return_annotation


class Staff:
    pass


class ClientStaff:
    pass


@pytest.mark.parametrize(
    "annotation", [CognitoUser[Staff], CognitoUser[Staff | ClientStaff]]
)
def test_users_with_records_are_injected(annotation):
    def me(user, verbose: bool = False) -> str:
        raise NotImplementedError

    me.__annotations__["user"] = annotation
    resolver = Resolver(me, "Query", "me")
    assert list(resolver.injected) == ["user"]
    assert list(resolver.arguments) == ["verbose"]


def test_users_with_and_without_records_count_as_one_injected_type():
    def twice(first: CognitoUser, second: CognitoUser[Staff]) -> str:
        raise NotImplementedError

    with pytest.raises(SchemaError, match="more than one CognitoUser parameter"):
        _ = Resolver(twice, "Query", "twice").injected


@pytest.mark.parametrize(
    "record_type", [list[Staff], Annotated[Staff, "x"], Staff | list[Staff]]
)
def test_record_types_must_be_classes(record_type):
    def me(user) -> str:
        raise NotImplementedError

    me.__annotations__["user"] = CognitoUser[record_type]
    with pytest.raises(SchemaError, match="class or a union of classes"):
        _ = Resolver(me, "Query", "me").injected
