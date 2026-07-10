"""Startup checks for GitCode branch-repo token and access."""

from __future__ import annotations

import os

from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeAPIError

from bot1_pr_mirror.config import Bot1Config
from shared.logging.console import log


def _user_login(client: GitCode) -> str:
    try:
        user = client.users.me()
    except GitCodeAPIError as exc:
        return f"<users.me failed: {exc}>"
    for attr in ("login", "username", "name"):
        value = getattr(user, attr, None)
        if value:
            return str(value).strip()
    return "<unknown>"


def _branch_targets(config: Bot1Config) -> list:
    seen: set[str] = set()
    targets = []
    for target in config.mirror_map.entries.values():
        if not target.uses_external_branch_repo:
            continue
        key = target.branch_full_name
        if key in seen:
            continue
        seen.add(key)
        targets.append(target)
    default = config.mirror_map.default
    if default and default.uses_external_branch_repo and default.branch_full_name not in seen:
        targets.append(default)
    return targets


def log_gitcode_branch_token_status(config: Bot1Config) -> None:
    """Log which GitCode identity is used for external branch repos."""
    targets = _branch_targets(config)
    if not targets:
        return

    branch_keys = ", ".join(t.branch_full_name for t in targets)
    branch_file = os.getenv("GITCODE_BRANCH_TOKEN_FILE", "").strip()
    branch_env = bool(os.getenv("GITCODE_BRANCH_TOKEN", "").strip())

    if config.gitcode_branch_token == config.gitcode_token:
        log(
            "bot1",
            "warning: external branch repos configured but branch token equals main "
            f"GITCODE token. Repos: {branch_keys}. "
            "Set GITCODE_BRANCH_TOKEN (ConfigMap envFrom) or mount "
            "GITCODE_BRANCH_TOKEN_FILE.",
        )
        if branch_file:
            from pathlib import Path

            exists = Path(branch_file).is_file()
            log(
                "bot1",
                f"GITCODE_BRANCH_TOKEN_FILE={branch_file} exists={exists} "
                "(deployment must mount this path)",
            )
        elif not branch_env:
            log("bot1", "GITCODE_BRANCH_TOKEN env var is empty")
        return

    source = "GITCODE_BRANCH_TOKEN"
    if branch_file:
        source = f"GITCODE_BRANCH_TOKEN_FILE ({branch_file})"
    elif branch_env:
        source = "GITCODE_BRANCH_TOKEN env"

    with GitCode(api_key=config.gitcode_branch_token) as branch_client:
        branch_login = _user_login(branch_client)
    with GitCode(api_key=config.gitcode_token) as main_client:
        main_login = _user_login(main_client)

    log(
        "bot1",
        f"branch token via {source}: gitcode user={branch_login!r} "
        f"(main MR token user={main_login!r}) repos={branch_keys}",
    )

    with GitCode(api_key=config.gitcode_branch_token) as branch_client:
        for target in targets:
            owner = target.branch_repo_owner
            repo = target.branch_repo_name
            key = target.branch_full_name
            try:
                branch_client.repos.get(owner=owner, repo=repo)
                log("bot1", f"branch repo {key}: repos.get ok")
            except GitCodeAPIError as exc:
                log(
                    "bot1",
                    f"branch repo {key}: repos.get failed ({exc}). "
                    f"Fork/create under {branch_login!r} or grant token access.",
                )
