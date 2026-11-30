"""Tests for generating an AppSync API's deployment files in `pynamo.api.generate`."""

import json
import sys
import textwrap
import uuid

import pytest

from pynamo.api import Cognito, Iam, Router
from pynamo.api.generate import check, load_router, main, render, write

_APP = textwrap.dedent('''\
    from pynamo.api import Cognito, Iam, Router

    router = Router(user_pools={"staff": "eu-west-2_Staff"}, multi_auth=True)
    not_a_router = 42


    @router.mutation(auth=[Iam()])
    def sync_sites() -> bool:
        """Sync sites from the backend."""
        return True


    @router.query(auth=[Cognito(pools=["staff"])])
    def get_site(site_id: str) -> str:
        """Get a site.

        Args:
            site_id: The site's ID
        """
        return site_id


    @router.query(auth=[Cognito(pools=["staff"])])
    def all_sites() -> list[str]:
        return []
''')


def _router() -> Router:
    """A router with queries and a mutation, registered out of order."""
    router = Router(user_pools={"staff": "eu-west-2_Staff"}, multi_auth=True)

    @router.mutation(auth=[Iam()])
    def sync_sites() -> bool:
        return True

    @router.query(auth=[Cognito(pools=["staff"])])
    def get_site(site_id: str) -> str:
        return site_id

    @router.query(auth=[Cognito(pools=["staff"])])
    def all_sites() -> list[str]:
        return []

    return router


@pytest.fixture
def app(tmp_path, monkeypatch) -> str:
    """Write an app module into a working directory, returning its import name."""
    # A fresh name per test, so each imports its own module
    name = f"app_{uuid.uuid4().hex}"
    (tmp_path / f"{name}.py").write_text(_APP, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))
    return name


def test_manifest_lists_root_fields_in_a_stable_order():
    assert _router().resolver_manifest() == [
        {"type": "Mutation", "field": "syncSites"},
        {"type": "Query", "field": "allSites"},
        {"type": "Query", "field": "getSite"},
    ]


def test_render_ends_each_file_with_a_newline():
    files = render(_router())

    assert files["schema.graphql"] == _router().sdl() + "\n"
    assert json.loads(files["resolvers.json"]) == _router().resolver_manifest()
    assert files["resolvers.json"].endswith("]\n")


def test_render_is_the_same_every_time():
    assert render(_router()) == render(_router())


def test_written_files_pass_the_check(tmp_path):
    write(_router(), tmp_path / "appsync")

    assert check(_router(), tmp_path / "appsync") == []
    assert b"\r\n" not in (tmp_path / "appsync" / "schema.graphql").read_bytes()


def test_check_ignores_line_endings(tmp_path):
    write(_router(), tmp_path)
    schema = tmp_path / "schema.graphql"
    schema.write_bytes(schema.read_bytes().replace(b"\n", b"\r\n"))

    assert check(_router(), tmp_path) == []


def test_check_lists_missing_and_changed_files(tmp_path):
    write(_router(), tmp_path)
    (tmp_path / "resolvers.json").unlink()
    with (tmp_path / "schema.graphql").open("a", encoding="utf-8") as file:
        file.write("# edited by hand\n")

    assert check(_router(), tmp_path) == ["schema.graphql", "resolvers.json"]


def test_load_router(app):
    router = load_router(f"{app}:router")

    assert [entry["field"] for entry in router.resolver_manifest()] == [
        "syncSites",
        "allSites",
        "getSite",
    ]


@pytest.mark.parametrize(
    ("path", "error", "message"),
    [
        ("{app}", ValueError, "module:attribute"),
        ("{app}:not_a_router", TypeError, "int, not a Router"),
        ("{app}:missing", AttributeError, "missing"),
        ("missing_module_for_pynamo:router", ImportError, "missing_module_for_pynamo"),
    ],
)
def test_load_router_errors(app, path, error, message):
    with pytest.raises(error, match=message):
        load_router(path.format(app=app))


def test_main_writes_then_checks(app, tmp_path, capsys):
    out = tmp_path / "infra"

    assert main([f"{app}:router", "--out", str(out)]) == 0
    assert main([f"{app}:router", "--out", str(out), "--check"]) == 0
    assert "up to date" in capsys.readouterr().out

    schema = (out / "schema.graphql").read_text(encoding="utf-8")
    assert '"""The site\'s ID"""' in schema
    assert "syncSites: Boolean! @aws_iam" in schema


def test_main_check_fails_when_out_of_date(app, tmp_path, capsys):
    out = tmp_path / "infra"
    main([f"{app}:router", "--out", str(out)])
    (out / "resolvers.json").write_text("[]\n", encoding="utf-8")

    assert main([f"{app}:router", "--out", str(out), "--check"]) == 1
    assert "resolvers.json is out of date" in capsys.readouterr().out


def test_main_can_leave_out_auth_directives(app, tmp_path):
    main([f"{app}:router", "--out", str(tmp_path), "--no-auth-directives"])

    assert "@aws" not in (tmp_path / "schema.graphql").read_text(encoding="utf-8")


def test_main_reports_a_router_that_cant_be_loaded(app, tmp_path, capsys):
    assert main([f"{app}:not_a_router", "--out", str(tmp_path)]) == 2
    assert "not a Router" in capsys.readouterr().err
