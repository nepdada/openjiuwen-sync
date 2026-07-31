"""Bot3 console logging — quiet by default, verbose via ``BOT3_LOG_VERBOSE``.

Routine per-webhook noise (queue start, echo/actor skips, field dumps) is
gated behind ``verbose=True``. Failures, creates/updates/deferred, and
startup still always emit.
"""

from __future__ import annotations

import os

from shared.config import parse_env_bool
from shared.logging.console import log as _emit

_VERBOSE = False


def configure_log_verbose(*, verbose: bool | None = None) -> None:
    """Set verbose flag; ``None`` reads ``BOT3_LOG_VERBOSE`` (default false)."""
    global _VERBOSE
    if verbose is None:
        _VERBOSE = parse_env_bool(os.getenv("BOT3_LOG_VERBOSE", ""), default=False)
    else:
        _VERBOSE = bool(verbose)


def log_verbose_enabled() -> bool:
    return _VERBOSE


def log(prefix: str, message: str, *, verbose: bool = False) -> None:
    """Emit a log line. When ``verbose`` is true, requires ``BOT3_LOG_VERBOSE``."""
    if verbose and not _VERBOSE:
        return
    _emit(prefix, message)
