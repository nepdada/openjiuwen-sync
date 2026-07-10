"""Console output helpers (ANSI colors)."""

from __future__ import annotations


class Colors:
    BLUE = "\033[34m"
    GREEN = "\033[32m"
    RED = "\033[31m"
    END = "\033[0m"


def log(prefix: str, message: str, *, verbose: bool = True) -> None:
    """Simple prefixed log line (mirrors check-main-sha.sh ``log``)."""
    if verbose:
        print(f"[{prefix}] {message}", flush=True)
