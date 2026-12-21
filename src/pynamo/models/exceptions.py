"""Exceptions raised by `DynamoModel` and its keys when an item or a key value is missing.

Both are `KeyError`s, so code catching `KeyError` still catches them.
"""


class ItemNotFoundError(KeyError):
    """No item in the table has the primary key asked for, raised by `get` and `update`."""


class MissingAttributeError(KeyError):
    """A key is built from an attribute that was given no value.

    Raised when a key mapping, e.g. for `get`, `update`, `remove` or `query`, leaves out
    an attribute the key needs, or a model is missing a value one of its keys is built
    from.
    """
