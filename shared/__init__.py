"""Shared utilities for Bot 0 / Bot 1 / Bot 2.

Set ``PYTHONPATH`` to the repo root when running bots::

    from shared.config import read_token_file, load_mirror_map
    from shared.logging.console import log
    from shared.logging.notify import send_notification
    from shared.utils.sha import normalize_sha
"""

__all__ = [
    "config",
    "logging",
    "retry",
    "utils",
]
