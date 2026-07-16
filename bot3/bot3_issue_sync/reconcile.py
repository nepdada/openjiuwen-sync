"""Future GitCode reconciliation entrypoint."""

from __future__ import annotations


def run_once(*args: object, **kwargs: object) -> None:
    """Reconciliation is intentionally deferred beyond Bot3 v1."""
    raise NotImplementedError("Bot3 reconciliation is not implemented")
