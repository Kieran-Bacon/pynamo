"""Describing failures without the stored values that caused them.

Logs and error messages outlive the data they mention, and Lambda logs every uncaught
exception, so neither should quote the items an application stores.
"""

import pydantic


def describe_failures(error: pydantic.ValidationError) -> str:
    """List where each validation failure is and its type, without the failing value.

    Pydantic's messages are left out too, as a custom validator's may quote the value.
    E.g. `email (missing), address.postcode (string_type)`.
    """
    failures = [
        f"{'.'.join(map(str, detail['loc']))} ({detail['type']})"
        for detail in error.errors(include_input=False)
    ]
    return ", ".join(failures)
