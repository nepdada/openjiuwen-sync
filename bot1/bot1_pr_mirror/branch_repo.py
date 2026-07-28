"""Ensure GitCode branch repos exist (fork from MR target when missing)."""

from __future__ import annotations

import time

from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeAPIError

from shared.logging.console import log

# GitCode fork API: 1 call per user per minute.
_FORK_COOLDOWN_SECONDS = 70.0
_fork_cooldown_until: dict[str, float] = {}
_assumed_branch_repos: set[str] = set()


class BranchRepoForkDeferred(Exception):
    """Fork API is rate-limited or on cooldown; retry later."""

    def __init__(self, branch_key: str, *, retry_after: float) -> None:
        self.branch_key = branch_key
        self.retry_after = retry_after
        super().__init__(
            f"branch repo fork deferred for {branch_key}; retry in {retry_after:.0f}s",
        )


def clear_fork_cooldowns() -> None:
    """Clear in-process fork cooldown state (tests only)."""
    _fork_cooldown_until.clear()
    _assumed_branch_repos.clear()


def clear_branch_repo_assumption(branch_owner: str, branch_repo: str) -> None:
    """Drop cached \"repo exists\" for a branch repo (e.g. after push 403)."""
    _assumed_branch_repos.discard(f"{branch_owner}/{branch_repo}")


def ensure_branch_repo_forked(
    client: GitCode,
    *,
    mr_owner: str,
    mr_repo: str,
    branch_owner: str,
    branch_repo: str,
) -> bool:
    """Ensure the external branch repo exists; fork from the MR target repo if not.

    Returns True when a new fork was created.
    """
    branch_key = f"{branch_owner}/{branch_repo}"
    source_key = f"{mr_owner}/{mr_repo}"

    if branch_key in _assumed_branch_repos:
        log("bot1", f"branch repo {branch_key} assumed present (fork/get mismatch)")
        return False

    if _branch_repo_exists(client, branch_owner, branch_repo):
        _fork_cooldown_until.pop(branch_key, None)
        _assumed_branch_repos.add(branch_key)
        log("bot1", f"branch repo {branch_key} already exists")
        return False

    remaining = _fork_cooldown_remaining(branch_key)
    if remaining is not None:
        raise BranchRepoForkDeferred(branch_key, retry_after=remaining)

    log("bot1", f"branch repo {branch_key} missing; forking from {source_key}")
    _set_fork_cooldown(branch_key)
    try:
        client.repos.fork(
            owner=mr_owner,
            repo=mr_repo,
            namespace=branch_owner,
            path=branch_repo,
            name=branch_repo,
        )
    except GitCodeAPIError as exc:
        if _is_repo_already_exists_error(exc):
            _fork_cooldown_until.pop(branch_key, None)
            _assumed_branch_repos.add(branch_key)
            if _branch_repo_exists(client, branch_owner, branch_repo):
                log("bot1", f"branch repo {branch_key} already exists (confirmed after fork)")
            else:
                log(
                    "bot1",
                    f"branch repo {branch_key} reported present by fork API "
                    f"but repos.get still missing — continuing",
                )
            return False
        if _is_rate_limited(exc):
            _set_fork_cooldown(branch_key)
            if _branch_repo_exists(client, branch_owner, branch_repo):
                _fork_cooldown_until.pop(branch_key, None)
                log("bot1", f"branch repo {branch_key} exists after fork rate limit")
                return False
            retry_after = _fork_cooldown_remaining(branch_key) or _FORK_COOLDOWN_SECONDS
            log(
                "bot1",
                f"branch repo fork rate limited for {branch_key}; retry in {retry_after:.0f}s",
            )
            raise BranchRepoForkDeferred(branch_key, retry_after=retry_after) from exc
        _fork_cooldown_until.pop(branch_key, None)
        raise

    _fork_cooldown_until.pop(branch_key, None)
    _assumed_branch_repos.add(branch_key)
    log("bot1", f"forked branch repo {branch_key} from {source_key}")
    return True


def _fork_cooldown_remaining(branch_key: str) -> float | None:
    until = _fork_cooldown_until.get(branch_key)
    if until is None:
        return None
    remaining = until - time.monotonic()
    if remaining <= 0:
        _fork_cooldown_until.pop(branch_key, None)
        return None
    return remaining


def _set_fork_cooldown(branch_key: str) -> None:
    _fork_cooldown_until[branch_key] = time.monotonic() + _FORK_COOLDOWN_SECONDS


def _branch_repo_exists(client: GitCode, owner: str, repo: str) -> bool:
    try:
        client.repos.get(owner=owner, repo=repo)
        return True
    except GitCodeAPIError as exc:
        if _is_repo_not_found(exc):
            return False
        raise


def _is_repo_not_found(exc: GitCodeAPIError) -> bool:
    """GitCode may return ``error_code: 404`` in JSON while HTTP status is not 404."""
    if exc.status_code == 404:
        return True
    payload = exc.payload
    if isinstance(payload, dict):
        error_code = payload.get("error_code")
        if error_code == 404 or str(error_code) == "404":
            return True
        error_message = str(payload.get("error_message") or "").lower()
        if "project not found" in error_message:
            return True
    text = str(exc).lower()
    return "project not found" in text


def _is_rate_limited(exc: GitCodeAPIError) -> bool:
    if exc.status_code == 429:
        return True
    payload = exc.payload
    if isinstance(payload, dict):
        error_code = payload.get("error_code")
        if error_code == 429 or str(error_code) == "429":
            return True
    text = str(exc).lower()
    if "429" in text and ("too large" in text or "too many" in text):
        return True
    return "the number of times the user invokes this api is too large" in text


def is_gitcode_rate_limited(exc: BaseException) -> bool:
    """Public helper for poller / reconcile 429 backoff."""
    if isinstance(exc, GitCodeAPIError):
        return _is_rate_limited(exc)
    text = str(exc).lower()
    if "429" in text and ("too large" in text or "too many" in text):
        return True
    return "the number of times the user invokes this api is too large" in text


def _is_repo_already_exists_error(exc: GitCodeAPIError) -> bool:
    """GitCode may return ``error_code: 422`` in JSON while HTTP status is 400."""
    payload = exc.payload
    if isinstance(payload, dict):
        error_message = str(payload.get("error_message") or "").lower()
        if "already exists" in error_message or "same name or path" in error_message:
            return True
        error_code = payload.get("error_code")
        if error_code in {409, 422} or str(error_code) in {"409", "422"}:
            return True
    if exc.status_code in {409, 422}:
        text = str(exc).lower()
        if "already exists" in text or "same name or path" in text:
            return True
    text = str(exc).lower()
    return "already exists" in text or "same name or path" in text
