"""Ensure GitHub fork repos exist for native MR export branches."""

from __future__ import annotations

import httpx

from bot0_gitcode_sync.github_client import GitHubSyncClient
from shared.logging.console import log


def ensure_github_fork_repo(
    client: GitHubSyncClient,
    *,
    upstream_repo: str,
    fork_repo: str,
) -> bool:
    """Ensure ``fork_repo`` exists; fork from ``upstream_repo`` when missing.

    Call with the fork PAT client (``GITHUB_FORK_TOKEN``). Private forks under
    the fork owner are often invisible to the upstream GitHub App token.

    Returns True when a new fork was created.
    """
    if client.repo_exists(fork_repo):
        log("bot0", f"github fork repo {fork_repo} already exists")
        return False

    fork_owner, fork_name = GitHubSyncClient.split_repo(fork_repo)
    log("bot0", f"github fork repo {fork_repo} missing; forking from {upstream_repo}")
    try:
        client.create_fork(
            upstream_repo,
            organization=fork_owner,
            name=fork_name,
        )
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code if exc.response is not None else 0
        if status in {422, 409} and client.repo_exists(fork_repo):
            log("bot0", f"github fork repo {fork_repo} already exists (confirmed after fork)")
            return False
        raise

    log("bot0", f"forked github repo {fork_repo} from {upstream_repo}")
    return True


def github_pr_head_from_fork(client: GitHubSyncClient, fork_repo: str, branch: str) -> str:
    owner = client.repo_owner_login(fork_repo)
    return f"{owner}:{branch}"


def verify_fork_belongs_to_upstream(
    client: GitHubSyncClient,
    *,
    upstream_repo: str,
    fork_repo: str,
) -> None:
    parent = client.repo_parent_full_name(fork_repo)
    if not parent:
        log(
            "bot0",
            f"WARN: github fork repo {fork_repo} has no parent; "
            f"cross-repo PR into {upstream_repo} may fail",
        )
        return
    if parent.lower() != upstream_repo.lower():
        log(
            "bot0",
            f"WARN: github fork repo {fork_repo} parent={parent} "
            f"does not match upstream {upstream_repo}",
        )
