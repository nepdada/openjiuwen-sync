"""Helpers for GitCode backport PR detection (Bot4 / Bot2 CLA).

Title marker is the Chinese substring 「回合」 (do not also match English
"backport").
"""

from __future__ import annotations

# Substring in MR title that marks a backport PR for CLA flip / Bot4 state.
BACKPORT_TITLE_MARKER = "回合"


def title_is_backport_pr(title: str | None) -> bool:
    """True when ``title`` contains the Chinese backport marker 「回合」."""
    return BACKPORT_TITLE_MARKER in str(title or "")
