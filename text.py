"""Small wording helpers, so a count of one never reads "1 commits"."""
from __future__ import annotations


def plural(n: int, one: str, many: str | None = None) -> str:
    """``plural(1, "file")`` is "1 file"; ``plural(3, "file")`` is "3 files"."""
    return f"{n:,} {one if n == 1 else (many or one + 's')}"
