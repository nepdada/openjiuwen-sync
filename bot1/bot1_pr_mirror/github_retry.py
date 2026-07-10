"""GitHub API retries with optional token rotation (GITHUB_POLL_TOKENS)."""

from __future__ import annotations

import time
from typing import Callable, TYPE_CHECKING, TypeVar

from shared.config.mirror_map import normalize_github_repo
from shared.logging.console import log
from shared.retry import is_transient_github_error

if TYPE_CHECKING:
    from bot1_pr_mirror.config import Bot1Config

T = TypeVar("T")


def github_api_tokens(config: Bot1Config) -> tuple[str, ...]:
    """Primary ``GITHUB_TOKEN`` first, then unique ``GITHUB_POLL_TOKENS`` entries."""
    tokens: list[str] = []
    for candidate in (config.github_token, *config.github_poll_tokens):
        if candidate and candidate not in tokens:
            tokens.append(candidate)
    return tuple(tokens)


def github_token_for_repo(config: Bot1Config, github_repo: str) -> str:
    """Pick a stable preferred token for ``github_repo`` (spread load across the pool)."""
    tokens = github_api_tokens(config)
    if not tokens:
        return config.github_token
    if len(tokens) == 1:
        return tokens[0]

    repos = sorted(config.mirror_map.mapped_github_repos())
    key = normalize_github_repo(github_repo)
    if key in repos:
        index = repos.index(key)
    else:
        index = sum(ord(ch) for ch in key)
    return tokens[index % len(tokens)]


def github_tokens_for_repo(config: Bot1Config, github_repo: str) -> tuple[str, ...]:
    """Preferred repo token first, then the rest of the pool for retry rotation."""
    preferred = github_token_for_repo(config, github_repo)
    ordered: list[str] = [preferred]
    for token in github_api_tokens(config):
        if token not in ordered:
            ordered.append(token)
    return tuple(ordered)


def call_github_with_retry(
    config: Bot1Config,
    fn: Callable[[str], T],
    *,
    log_label: str = "github api",
    github_repo: str | None = None,
) -> T:
    """Retry transient GitHub API failures, rotating through available tokens."""
    if github_repo:
        tokens = github_tokens_for_repo(config, github_repo)
    else:
        tokens = github_api_tokens(config)
    max_attempts = max(config.github_api_retry_attempts, 1)
    last_exc: BaseException | None = None
    had_transient = False

    for attempt in range(max_attempts):
        token = tokens[attempt % len(tokens)]
        token_hint = f"token#{attempt % len(tokens) + 1}/{len(tokens)}"
        if attempt > 0:
            log(
                "bot1",
                f"{log_label} retrying ({token_hint}, attempt {attempt + 1}/{max_attempts})",
            )
        try:
            result = fn(token)
            if had_transient:
                log(
                    "bot1",
                    f"{log_label} ok after {attempt + 1} attempt(s)",
                )
            return result
        except BaseException as exc:
            if not is_transient_github_error(exc):
                raise
            last_exc = exc
            had_transient = True
            if attempt >= max_attempts - 1:
                break
            delay = min(1.0 * (2**attempt), 10.0)
            log(
                "bot1",
                f"{log_label} transient error ({token_hint}, "
                f"attempt {attempt + 1}/{max_attempts}): {exc}; retry in {delay:.0f}s",
            )
            time.sleep(delay)

    assert last_exc is not None
    log(
        "bot1",
        f"{log_label} failed after {max_attempts} attempts: {last_exc}",
    )
    raise last_exc
