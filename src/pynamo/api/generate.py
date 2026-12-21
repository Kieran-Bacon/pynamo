"""Write the files an AppSync API is deployed with, generated from a `Router`.

Two files are written to a directory:

- `schema.graphql`: the router's schema, from `Router.sdl()`
- `resolvers.json`: the root fields to attach the Lambda function to, from
  `Router.resolver_manifest()`

Run it with the import path of the router, as `module:attribute`:

    python -m pynamo.api.generate appsync_api.app:router --out infra/appsync

`--check` writes nothing, and exits with status 1 if either file differs from what
would be generated, for use in CI. Both files are generated the same way on every run
and end with a newline, and line endings are ignored when comparing, so only a real
change fails the check.
"""

import argparse
import functools
import importlib
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .exceptions import GraphQLApiError
from .router import Router

SCHEMA_FILE = "schema.graphql"
"""The name of the file holding the schema."""

RESOLVERS_FILE = "resolvers.json"
"""The name of the file listing the root fields to attach the Lambda function to."""


def load_router(path: str) -> Router:
    """Import a router from its `module:attribute` path, relative to the working directory.

    Raises:
        ValueError: If the path isn't `module:attribute`
        ImportError: If the module can't be imported
        AttributeError: If the module has no such attribute
        TypeError: If the attribute isn't a `Router`
    """
    module_name, _, attribute = path.partition(":")
    if not module_name or not attribute:
        raise ValueError(f"Expected a router as 'module:attribute', not {path!r}")

    # Import the app's modules as its own scripts would, from the working directory
    if os.getcwd() not in sys.path:
        sys.path.insert(0, os.getcwd())
    module = importlib.import_module(module_name)
    # Follow dotted attributes, such as `app:api.router`
    router = functools.reduce(getattr, attribute.split("."), module)
    if not isinstance(router, Router):
        raise TypeError(f"{path} is a {type(router).__name__}, not a Router")
    return router


def render(router: Router, include_auth_directives: bool = True) -> dict[str, str]:
    """Generate the content of each file, by file name.

    Args:
        router: The router to generate the files from
        include_auth_directives: Whether the schema carries the authorisation
            directives; see `Router.sdl()`

    Raises:
        SchemaError: If a resolver can't be represented in the schema
    """
    manifest = json.dumps(router.resolver_manifest(), indent=2)
    return {
        SCHEMA_FILE: router.sdl(include_auth_directives) + "\n",
        RESOLVERS_FILE: manifest + "\n",
    }


def write(
    router: Router, directory: Path, include_auth_directives: bool = True
) -> None:
    """Write both files into a directory, creating it if needed.

    Raises:
        SchemaError: If a resolver can't be represented in the schema
    """
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in render(router, include_auth_directives).items():
        # Write `\n` line endings on every platform, so the files match everywhere
        (directory / name).write_text(text, encoding="utf-8", newline="\n")


def check(
    router: Router, directory: Path, include_auth_directives: bool = True
) -> list[str]:
    """List the files in a directory that are missing or differ from those generated.

    Raises:
        SchemaError: If a resolver can't be represented in the schema
    """
    differing = []
    for name, text in render(router, include_auth_directives).items():
        path = directory / name
        current = path.read_text(encoding="utf-8") if path.exists() else None
        # A checkout may convert line endings, which isn't a change to the content
        if current is None or current.replace("\r\n", "\n") != text:
            differing.append(name)
    return differing


def _parser() -> argparse.ArgumentParser:
    """Create the command line's argument parser."""
    parser = argparse.ArgumentParser(
        prog="pynamo-appsync",
        description=f"Write {SCHEMA_FILE} and {RESOLVERS_FILE} for an AppSync API.",
    )
    parser.add_argument("router", help="the router's import path, as module:attribute")
    parser.add_argument(
        "--out", required=True, type=Path, help="the directory to write the files to"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="write nothing, and exit with status 1 if the files are out of date",
    )
    parser.add_argument(
        "--no-auth-directives",
        action="store_true",
        help="leave the authorisation directives out of the schema",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line.

    Returns:
        0 on success, 1 if `--check` finds files out of date, and 2 if the router
        can't be loaded or its schema can't be generated
    """
    arguments = _parser().parse_args(argv)
    include_auth_directives = not arguments.no_auth_directives
    try:
        router = load_router(arguments.router)
        if arguments.check:
            differing = check(router, arguments.out, include_auth_directives)
        else:
            write(router, arguments.out, include_auth_directives)
            differing = []
    except (
        ImportError,
        ValueError,
        AttributeError,
        TypeError,
        GraphQLApiError,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    for name in differing:
        print(
            f"{arguments.out / name} is out of date; run without --check to update it"
        )
    if not differing:
        action = "are up to date" if arguments.check else "written"
        print(f"{SCHEMA_FILE} and {RESOLVERS_FILE} {action} in {arguments.out}")
    return 1 if differing else 0


if __name__ == "__main__":
    sys.exit(main())
