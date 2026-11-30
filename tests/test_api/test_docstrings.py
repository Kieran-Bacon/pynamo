"""Tests for reading schema descriptions from docstrings in `pynamo.api.docstrings`."""

from pynamo.api.docstrings import Docstring, parse_docstring


def test_sections_are_split_from_the_summary():
    def get_site(site_id: str, verbose: bool) -> None:
        """Get a site.

        Looks the site up by its ID.

        Args:
            site_id: The site's ID, as given
                when it was created
            verbose (bool): Whether to include
                every detail

        Returns:
            The site

        Raises:
            KeyError: If there's no such site
        """

    assert parse_docstring(get_site.__doc__) == Docstring(
        summary="Get a site.\n\nLooks the site up by its ID.",
        attributes={},
        args={
            "site_id": "The site's ID, as given when it was created",
            "verbose": "Whether to include every detail",
        },
    )


def test_attributes_are_read():
    class Site:
        """A site.

        Attributes:
            name: The site's name
            tags: Its tags
        """

    docstring = parse_docstring(Site.__doc__)

    assert docstring.summary == "A site."
    assert docstring.attributes == {"name": "The site's name", "tags": "Its tags"}


def test_one_line_and_missing_docstrings():
    assert parse_docstring("Just a summary.") == Docstring("Just a summary.", {}, {})
    assert parse_docstring(None) == Docstring(None, {}, {})


def test_a_docstring_of_only_sections_has_no_summary():
    doc = """Args:
        site_id: The site's ID
    """

    assert parse_docstring(doc) == Docstring(None, {}, {"site_id": "The site's ID"})


def test_entries_without_text_are_empty():
    doc = """Summary.

    Args:
        site_id:
            The site's ID
        empty:
    """

    assert parse_docstring(doc).args == {"site_id": "The site's ID", "empty": ""}
