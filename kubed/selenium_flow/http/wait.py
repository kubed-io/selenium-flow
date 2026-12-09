"""``?wait=`` on `GET /browser`: the durations kubed-mcp's library reads take.

A copy of kubed-mcp's grammar (``kubed.mcp._wait.duration``, which is private),
held equal to it by a test, so a duration means one thing on both surfaces:
`30s`, `1500ms`, `2m`, bare whole seconds, `0` for none. A value that is not
one is no wait, never an error (DLV-5).
"""

from __future__ import annotations

import re

# ASCII digits only, at most 10 of them, as kubed-mcp bounds them.
_DURATION = re.compile(r"([0-9]{1,10})(ms|s|m)?")


def duration(value: str) -> float | None:
    """The seconds ``value`` names, ``0.0`` for no wait; None for anything that
    is not a whole number then ``ms``, ``s`` or ``m``, or bare seconds."""
    found = _DURATION.fullmatch(value)
    if found is None:
        return None
    number, unit = int(found[1]), found[2]
    if unit == "ms":
        return number / 1000
    return float(number * 60 if unit == "m" else number)


def seconds(value: str | None) -> float | None:
    """How long a read asked to wait: None for no ``wait``, ``0``, or a value
    that does not parse, which answers at once."""
    if value is None:
        return None
    return duration(value) or None
