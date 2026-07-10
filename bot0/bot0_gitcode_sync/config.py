"""Bot 0 configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from shared.config import (
    DEFAULT_CONFIG_FILE,
    DEFAULT_GITHUB_TOKEN_FILES,
    DEFAULT_GITCODE_TOKEN_FILES,
    MirrorMap,
    MirrorTarget,
    first_existing_file,
    load_env_file_into_os,
    load_mirror_map,
    read_token_file,
    resolve_env_file,
)

DEFAULT_BOT0_ENV_FILES = (
    "/opt/prowx-deploy/bot0.env",
    "/root/bot0.env",
)
DEFAULT_BOT0_DATA_DIR = "/data/bot0"
DEFAULT_GITCODE_WEBHOOK_SECRET_FILES = (
    "/secrets/gitcode-webhook/secret",
    "/opt/prowx-secrets/gitcode-webhook-secret",
)


@dataclass(frozen=True)
class Bot0Config:
    github_token: str
    gitcode_token: str
    mirror_map: MirrorMap
    github_clone_url_template: str
    gitcode_clone_url_template: str
    state_file: Path
    git_workdir: Path
    force_push: bool
    push_retry_attempts: int
    api_retry_attempts: int
    listen_host: str
    listen_port: int
    webhook_secret: str
    skip_git_sync: bool
    default_github_repo: str
    merged_label: str
    merge_github_pr: bool
    github_pr_merge_method: str
    poll_interval_seconds: int
    poll_merged_limit: int

    def gitcode_remote_url(self, target: MirrorTarget) -> str:
        return self.gitcode_clone_url_template.format(
            token=self.gitcode_token,
            owner=target.gitcode_owner,
            repo=target.gitcode_repo,
        )

    def github_remote_url(self, github_repo: str) -> str:
        owner, repo = github_repo.split("/", 1)
        return self.github_clone_url_template.format(
            token=self.github_token,
            owner=owner,
            repo=repo,
        )

    def resolve_gitcode_target(self, gitcode_owner: str, gitcode_repo: str) -> Optional[MirrorTarget]:
        gc_full = f"{gitcode_owner}/{gitcode_repo}"
        for target in self.mirror_map.entries.values():
            if target.full_name == gc_full:
                return target
        if self.mirror_map.default and self.mirror_map.default.full_name == gc_full:
            return self.mirror_map.default
        return None

    def resolve_github_repo(self, gitcode_owner: str, gitcode_repo: str) -> Optional[str]:
        gc_full = f"{gitcode_owner}/{gitcode_repo}"
        matches = [
            github_repo
            for github_repo, target in self.mirror_map.entries.items()
            if target.full_name == gc_full
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return None
        if self.mirror_map.default and self.mirror_map.default.full_name == gc_full:
            if self.default_github_repo:
                return self.default_github_repo
            if len(self.mirror_map.entries) == 1:
                return next(iter(self.mirror_map.entries))
        return None


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _resolve_bot0_env_file(script_dir: Path) -> Optional[Path]:
    explicit = os.getenv("ENV_FILE", "").strip()
    if explicit:
        path = Path(explicit)
        return path if _safe_is_file(path) else None
    for candidate in (*DEFAULT_BOT0_ENV_FILES, script_dir / "bot0.env", script_dir / ".env"):
        path = Path(candidate)
        if _safe_is_file(path):
            return path
    found = resolve_env_file(script_dir)
    return found if found and _safe_is_file(found) else None


def _resolve_data_paths() -> tuple[Path, Path]:
    data_dir = os.getenv("BOT0_DATA_DIR", "").strip()
    if data_dir:
        root = Path(data_dir)
        return root / "bot0-state.json", root / "git-sync"
    return (
        Path(os.getenv("BOT0_STATE_FILE", "data/bot0-state.json")),
        Path(os.getenv("BOT0_GIT_WORKDIR", "data/git-sync")),
    )


def load_config(*, env_dir: Optional[Path] = None) -> Bot0Config:
    script_dir = env_dir or Path(__file__).resolve().parents[1]
    env_file = _resolve_bot0_env_file(script_dir)
    if env_file:
        load_env_file_into_os(env_file)

    github_token = os.getenv("GITHUB_TOKEN", "").strip()
    if not github_token:
        github_token = read_token_file(
            os.getenv("GITHUB_TOKEN_FILE", "").strip()
            or first_existing_file(DEFAULT_GITHUB_TOKEN_FILES)
        )

    gitcode_token = os.getenv("GITCODE_ACCESS_TOKEN", "").strip()
    if not gitcode_token:
        gitcode_token = read_token_file(
            os.getenv("GITCODE_TOKEN_FILE", "").strip()
            or first_existing_file(DEFAULT_GITCODE_TOKEN_FILES)
        )

    prow_path = Path(os.getenv("PROW_CONFIG", DEFAULT_CONFIG_FILE))
    mirror_map = load_mirror_map(prow_path=prow_path if _safe_is_file(prow_path) else None)

    if not github_token:
        raise ValueError("GITHUB_TOKEN or GITHUB_TOKEN_FILE is required")
    if not gitcode_token:
        raise ValueError("GITCODE_ACCESS_TOKEN or GITCODE_TOKEN_FILE is required")
    if not mirror_map.entries and mirror_map.default is None:
        raise ValueError("BOT_MIRROR_MAP or GITCODE_OWNER/GITCODE_REPO is required")

    state_file, git_workdir = _resolve_data_paths()

    webhook_secret = os.getenv("GITCODE_WEBHOOK_SECRET", "").strip()
    if not webhook_secret:
        webhook_secret = read_token_file(
            os.getenv("GITCODE_WEBHOOK_SECRET_FILE", "").strip()
            or first_existing_file(DEFAULT_GITCODE_WEBHOOK_SECRET_FILES)
        )

    return Bot0Config(
        github_token=github_token,
        gitcode_token=gitcode_token,
        mirror_map=mirror_map,
        github_clone_url_template=os.getenv(
            "GITHUB_CLONE_URL_TEMPLATE",
            "https://x-access-token:{token}@github.com/{owner}/{repo}.git",
        ),
        gitcode_clone_url_template=os.getenv(
            "GITCODE_CLONE_URL_TEMPLATE",
            os.getenv(
                "GITCODE_PUSH_URL_TEMPLATE",
                "https://oauth2:{token}@gitcode.com/{owner}/{repo}.git",
            ),
        ),
        state_file=state_file,
        git_workdir=git_workdir,
        force_push=_env_bool("BOT0_FORCE_PUSH", True),
        push_retry_attempts=int(os.getenv("BOT0_PUSH_RETRY_ATTEMPTS", "3")),
        api_retry_attempts=int(os.getenv("BOT0_API_RETRY_ATTEMPTS", "3")),
        listen_host=os.getenv("BOT0_LISTEN_HOST", "0.0.0.0").strip() or "0.0.0.0",
        listen_port=int(os.getenv("BOT0_LISTEN_PORT", "8082")),
        webhook_secret=webhook_secret,
        skip_git_sync=_env_bool("BOT0_SKIP_GIT_SYNC", False),
        default_github_repo=os.getenv("BOT0_DEFAULT_GITHUB_REPO", "").strip(),
        merged_label=os.getenv("BOT0_MERGED_LABEL", "merged").strip(),
        merge_github_pr=_env_bool("BOT0_MERGE_GITHUB_PR", False),
        github_pr_merge_method=os.getenv("BOT0_GITHUB_PR_MERGE_METHOD", "merge").strip() or "merge",
        poll_interval_seconds=int(os.getenv("BOT0_POLL_INTERVAL_SECONDS", "60")),
        poll_merged_limit=int(os.getenv("BOT0_POLL_MERGED_LIMIT", "50")),
    )
