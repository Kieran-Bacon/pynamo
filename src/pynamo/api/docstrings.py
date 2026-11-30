"""Descriptions for the schema, read from Google-style docstrings.

A docstring's prose before its first section is the description of the type or field
it documents. Its `Attributes:` entries describe a model's fields, and its `Args:`
entries a resolver's arguments:

    class Site(BaseModel):
        \"\"\"A site, holding equipment.

        Attributes:
            name: The site's name, as shown to clients
        \"\"\"

Other sections, such as `Returns:` and `Raises:`, are left out of the schema. A section
starts with a line of only its name and a colon, and its entries are indented beneath
it as `name: text` or `name (type): text`; lines indented further continue the entry.
"""

import inspect
import re
from typing import NamedTuple

_SECTION = re.compile(r"^(\w[\w ]*):\s*$")
"""A section header, such as `Args:`, on a line of its own."""

_ENTRY = re.compile(r"^\**(\w+)(?:\s*\([^)]*\))?\s*:\s*(.*)$")
"""An entry in a section, as `name: text` or `name (type): text`."""

_ENTRY_SECTIONS = {
    "Args": "args",
    "Arguments": "args",
    "Parameters": "args",
    "Attributes": "attributes",
}
"""The sections whose entries are kept, by header, with where they're kept."""


class Docstring(NamedTuple):
    """The parts of a docstring the schema uses.

    Attributes:
        summary: The prose before the first section, or None if there's none
        attributes: Each `Attributes:` entry's text, by name
        args: Each `Args:` entry's text, by name
    """

    summary: str | None
    attributes: dict[str, str]
    args: dict[str, str]


def _entries(lines: list[str]) -> dict[str, str]:
    """Read a section's entries, joining each entry's continuation lines.

    Args:
        lines: The lines beneath the section's header, up to the next section
    """
    entries: dict[str, list[str]] = {}
    entry_indent: int | None = None
    name = None
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        indent = len(line) - len(line.lstrip())
        match = _ENTRY.match(stripped)
        # An entry starts at the section's entry indent; deeper lines continue it
        if match and (entry_indent is None or indent <= entry_indent):
            entry_indent = indent
            name = match.group(1)
            entries[name] = [match.group(2)] if match.group(2) else []
        elif name is not None:
            entries[name].append(stripped)
    return {name: " ".join(parts) for name, parts in entries.items()}


def parse_docstring(doc: str | None) -> Docstring:
    """Split a docstring into its summary and the entries of its kept sections."""
    if doc is None:
        return Docstring(None, {}, {})

    # Group the lines into the prose before any section, then each section's lines
    summary: list[str] = []
    sections: dict[str, list[str]] = {}
    current: list[str] | None = summary
    for line in inspect.cleandoc(doc).splitlines():
        header = _SECTION.match(line)
        if header:
            kept = _ENTRY_SECTIONS.get(header.group(1))
            # Lines of sections the schema doesn't use are dropped
            current = sections.setdefault(kept, []) if kept else None
        elif current is not None:
            current.append(line)

    text = "\n".join(summary).strip()
    return Docstring(
        summary=text or None,
        attributes=_entries(sections.get("attributes", [])),
        args=_entries(sections.get("args", [])),
    )
