"""Bot 4 configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from shared.bot4_pr_sync import DEFAULT_BOT4_BRANCH_PREFIX, SYNC_MANAGED_LABEL
from shared.config import (
    DEFAULT_GITHUB_FORK_TOKEN_FILES,
    DEFAULT_GITCODE_TOKEN_FILES,
    MirrorMap,
    MirrorTarget,
    first_existing_file,
    load_env_file_into_os,
    load_mirror_map,
    parse_env_bool,
    read_token_file,
    resolve_env_file,
)
from shared.github_app import GitHubAppCredentials, load_github_app_credentials_from_env
from shared.logging.console import log

DEFAULT_BOT4_ENV_FILES = (
    "/opt/prowx-deploy/bot4.env",
    "/root/bot4.env",
)
DEFAULT_BOT4_DATA_DIR = "/data/bot4"
DEFAULT_BOT3_STATE_FILES = (
    "/data/bot3/bot3-issue-state.json",
    "/data/bot3/state.json",
)
DEFAULT_BOT1_STATE_FILES = (
    "/data/bot1/bot1-state.json",
)
DEFAULT_BOT0_STATE_FILES = (
    "/data/bot0/bot0-state.json",
    "/data/bot0-studio/bot0-state.json",
)
DEFAULT_GITCODE_WEBHOOK_SECRET_FILES = (
    "/secrets/gitcode-webhook/secret",
    "/opt/prowx-secrets/gitcode-webhook-secret",
)
DEFAULT_CLA_YES_LABEL = "openJiuwen-cla/yes"
DEFAULT_CONFLICTED_LABEL = "conflicted"
DEFAULT_GITHUB_CLONE_URL = "https://x-access-token:{token}@github.com/{owner}/{repo}.git"
DEFAULT_GITCODE_CLONE_URL = "https://oauth2:{token}@gitcode.com/{owner}/{repo}.git"


@dataclass(frozen=True)
class Bot4Config:
    github_app: GitHubAppCredentials
    github_fork_token: str
    gitcode_token: str
    mirror_map: MirrorMap
    github_clone_url_template: str
    gitcode_clone_url_template: str
    data_dir: Path
    state_file: Path
    git_workdir: Path
    host: str
    port: int
    webhook_secret: str
    branch_prefix: str
    sync_managed_label: str
    cla_yes_label: str
    conflicted_label: str
    force_push: bool
    api_retry_attempts: int
    api_timeout_seconds: int
    # Test/Jenkins escape hatch: skip the GitCode CLA-yes label gate. Keep off in production.
    skip_cla_check: bool = False
    default_github_fork_repo: str = ""
    github_fork_token_configured: bool = False
    # Per-member GitHub PATs so the PR author field shows the real contributor.
    # Key: GitCode author login (lowercase). Value: that member's GitHub PAT.
    # Falls back to the App token when the author has no entry here.
    author_pr_tokens: dict[str, str] = field(default_factory=dict)
    # Bidirectional issue-link sync (reads Bot3's read-only state to cross-map issues).
    enable_issue_link_sync: bool = True
    issue_link_poll_seconds: int = 600
    issue_link_reconcile_batch_size: int = 20
    issue_link_reconcile_429_backoff_seconds: int = 3600
    bot3_state_file: Optional[Path] = None
    # Read-only Bot1 PR mirror state (optional; rewrite Bot1-mirrored PR refs).
    bot1_state_file: Optional[Path] = None
    # Read-only Bot0 native-export state (optional; rewrite exported PR refs).
    bot0_state_file: Optional[Path] = None
    # Cap concurrent MR processors (webhook + issue-link lanes share this).
    webhook_max_concurrent: int = 10
    # Merge-mapping tombstones kept for body-rewrite; prune by age and hard cap.
    merge_tombstone_retention_days: int = 90
    merge_tombstone_max_entries: int = 10000

    def gitcode_remote_url(self, target: MirrorTarget) -> str:
        return self.gitcode_clone_url_template.format(
            token=self.gitcode_token,
            owner=target.gitcode_owner,
            repo=target.gitcode_repo,
        )

    def github_remote_url(self, github_repo: str, *, token: str) -> str:
        owner, repo = github_repo.split("/", 1)
        return self.github_clone_url_template.format(
            token=token,
            owner=owner,
            repo=repo,
        )

    def github_fork_remote_url(self, github_fork_repo: str) -> str:
        owner, repo = github_fork_repo.split("/", 1)
        return self.github_clone_url_template.format(
            token=self.github_fork_token,
            owner=owner,
            repo=repo,
        )

    def resolve_github_fork_repo(self, github_repo: str) -> Optional[str]:
        mapped = self.mirror_map.resolve_github_fork(github_repo)
        if mapped:
            return mapped
        default = (self.default_github_fork_repo or "").strip()
        return default or None


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _resolve_bot4_env_file(script_dir: Path) -> Optional[Path]:
    explicit = os.getenv("ENV_FILE", "").strip()
    if explicit:
        path = Path(explicit)
        return path if _safe_is_file(path) else None
    for candidate in (*DEFAULT_BOT4_ENV_FILES, script_dir / "bot4.env", script_dir / ".env"):
        path = Path(candidate)
        if _safe_is_file(path):
            return path
    found = resolve_env_file(script_dir)
    return found if found and _safe_is_file(found) else None


def _resolve_data_dir() -> Path:
    data_dir = os.getenv("BOT4_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir)
    return Path(DEFAULT_BOT4_DATA_DIR)


def _resolve_gitcode_token() -> str:
    token = os.getenv("GITCODE_TOKEN", "").strip()
    if not token:
        token = os.getenv("GITCODE_ACCESS_TOKEN", "").strip()
    if not token:
        token = read_token_file(
            os.getenv("GITCODE_TOKEN_FILE", "").strip()
            or first_existing_file(DEFAULT_GITCODE_TOKEN_FILES)
        )
    return token


def _resolve_github_fork_token() -> tuple[str, bool]:
    token = os.getenv("GITHUB_FORK_TOKEN", "").strip()
    if not token:
        token = read_token_file(
            os.getenv("GITHUB_FORK_TOKEN_FILE", "").strip()
            or first_existing_file(DEFAULT_GITHUB_FORK_TOKEN_FILES)
        )
    configured = bool(token)
    return token, configured


def _parse_author_token_pairs(raw: str, mapping: dict[str, str]) -> None:
    """Merge "login:token" pairs (space/comma/semicolon separated) into mapping."""
    for chunk in raw.replace(";", " ").replace(",", " ").split():
        login, sep, value = chunk.partition(":")
        if not sep or not login or not value:
            continue
        if value.startswith("file:"):
            value = read_token_file(value[len("file:") :])
        if value:
            mapping[login.strip().lower()] = value.strip()


def _parse_author_token_line(line: str, mapping: dict[str, str]) -> bool:
    """Parse one manifest line; True when a mapping entry was produced.

    Falls back to whole-line "login : value" parsing when space-splitting
    yields no valid pair (e.g. ``lisi : ghp_xxx`` with padded colons).
    """
    before = dict(mapping)
    _parse_author_token_pairs(line, mapping)
    if mapping != before:
        return True
    login, sep, value = line.partition(":")
    if not sep or not login.strip() or not value.strip():
        return False
    value = value.strip()
    if value.startswith("file:"):
        value = read_token_file(value[len("file:") :])
    if not value:
        return False
    mapping[login.strip().lower()] = value.strip()
    return True


def _parse_author_token_manifest(path: str) -> dict[str, str]:
    """Parse a multi-line token manifest: one "name:token" per line.

    Blank lines and lines starting with ``#`` are skipped. Values may also use
    ``file:`` prefixes to reference per-member Secret files.
    """
    mapping: dict[str, str] = {}
    text = Path(path).read_text(encoding="utf-8")
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not _parse_author_token_line(stripped, mapping):
            log("bot4", f"author token manifest line {line_no} ignored: {stripped[:40]}...")
    return mapping


def _resolve_author_pr_tokens() -> dict[str, str]:
    """Parse BOT4_AUTHOR_GITHUB_TOKENS: "gitcode_login:token" pairs.

    Forms::

        BOT4_AUTHOR_GITHUB_TOKENS=alice:file:/secrets/pr-authors/alice bob:ghp_xxx
        # Whole multi-line manifest (one name:token per line, '#' comments):
        BOT4_AUTHOR_GITHUB_TOKENS=file:/secrets/pr-authors/tokens.txt
    """
    raw = os.getenv("BOT4_AUTHOR_GITHUB_TOKENS", "").strip()
    if not raw:
        return {}
    if raw.startswith("file:"):
        return _parse_author_token_manifest(raw[len("file:") :])
    mapping: dict[str, str] = {}
    _parse_author_token_pairs(raw, mapping)
    return mapping


def _resolve_webhook_secret() -> str:
    secret = os.getenv("BOT4_WEBHOOK_SECRET", "").strip()
    if secret:
        return secret
    return read_token_file(
        os.getenv("BOT4_WEBHOOK_SECRET_FILE", "").strip()
        or first_existing_file(DEFAULT_GITCODE_WEBHOOK_SECRET_FILES)
    )


def _resolve_bot3_state_file() -> Optional[Path]:
    explicit = os.getenv("BOT3_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit)
    found = first_existing_file(DEFAULT_BOT3_STATE_FILES)
    return Path(found) if found else None


def _resolve_bot1_state_file() -> Optional[Path]:
    explicit = os.getenv("BOT1_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit)
    found = first_existing_file(DEFAULT_BOT1_STATE_FILES)
    return Path(found) if found else None


def _resolve_bot0_state_file() -> Optional[Path]:
    explicit = os.getenv("BOT0_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit)
    found = first_existing_file(DEFAULT_BOT0_STATE_FILES)
    return Path(found) if found else None


def _default_github_app_account(mirror_map: MirrorMap) -> str:
    for repo in sorted(mirror_map.mapped_github_repos()):
        if "/" in repo:
            return repo.split("/", 1)[0]
    return ""


def load_config(*, env_dir: Optional[Path] = None) -> Bot4Config:
    script_dir = env_dir or Path(__file__).resolve().parents[1]
    env_file = _resolve_bot4_env_file(script_dir)
    if env_file:
        load_env_file_into_os(env_file)

    mirror_map = load_mirror_map()

    github_app = load_github_app_credentials_from_env()
    if github_app is None:
        raise ValueError(
            "GitHub App auth required: set GITHUB_APP_ID + private key "
            "(GITHUB_APP_PRIVATE_KEY or GITHUB_APP_PRIVATE_KEY_FILE)"
        )
    if not github_app.installation_id and not github_app.account_login:
        account = os.getenv("GITHUB_APP_ACCOUNT", "").strip() or _default_github_app_account(
            mirror_map
        )
        if account:
            github_app = GitHubAppCredentials(
                app_id=github_app.app_id,
                private_key_pem=github_app.private_key_pem,
                installation_id=github_app.installation_id,
                account_login=account,
            )

    if not mirror_map.entries and mirror_map.default is None:
        raise ValueError("BOT_MIRROR_MAP or GITCODE_OWNER/GITCODE_REPO is required")

    gitcode_token = _resolve_gitcode_token()
    if not gitcode_token:
        raise ValueError("GITCODE_TOKEN / GITCODE_ACCESS_TOKEN is required")

    fork_token, fork_configured = _resolve_github_fork_token()
    if not fork_token:
        raise ValueError(
            "GITHUB_FORK_TOKEN is required to push Bot4 sync branches to the fork repo"
        )

    data_dir = _resolve_data_dir()
    return Bot4Config(
        github_app=github_app,
        github_fork_token=fork_token,
        gitcode_token=gitcode_token,
        mirror_map=mirror_map,
        github_clone_url_template=(
            os.getenv("GITHUB_CLONE_URL_TEMPLATE", DEFAULT_GITHUB_CLONE_URL).strip()
            or DEFAULT_GITHUB_CLONE_URL
        ),
        gitcode_clone_url_template=(
            os.getenv("GITCODE_CLONE_URL_TEMPLATE", DEFAULT_GITCODE_CLONE_URL).strip()
            or DEFAULT_GITCODE_CLONE_URL
        ),
        data_dir=data_dir,
        state_file=data_dir / "bot4-pr-state.json",
        git_workdir=data_dir / "git-sync",
        host=os.getenv("BOT4_HOST", "0.0.0.0").strip() or "0.0.0.0",
        port=int(os.getenv("BOT4_PORT", "8088")),
        webhook_secret=_resolve_webhook_secret(),
        branch_prefix=(
            os.getenv("BOT4_BRANCH_PREFIX", DEFAULT_BOT4_BRANCH_PREFIX).strip()
            or DEFAULT_BOT4_BRANCH_PREFIX
        ),
        sync_managed_label=(
            os.getenv("BOT4_SYNC_MANAGED_LABEL", SYNC_MANAGED_LABEL).strip()
            or SYNC_MANAGED_LABEL
        ),
        cla_yes_label=(
            os.getenv("BOT4_CLA_YES_LABEL", DEFAULT_CLA_YES_LABEL).strip()
            or DEFAULT_CLA_YES_LABEL
        ),
        conflicted_label=(
            os.getenv("BOT4_CONFLICTED_LABEL", DEFAULT_CONFLICTED_LABEL).strip()
            or DEFAULT_CONFLICTED_LABEL
        ),
        force_push=parse_env_bool(os.getenv("BOT4_FORCE_PUSH", ""), default=True),
        api_retry_attempts=int(os.getenv("BOT4_API_RETRY_ATTEMPTS", "3")),
        api_timeout_seconds=int(os.getenv("BOT4_API_TIMEOUT_SECONDS", "60")),
        skip_cla_check=parse_env_bool(os.getenv("BOT4_SKIP_CLA_CHECK", ""), default=False),
        author_pr_tokens=_resolve_author_pr_tokens(),
        default_github_fork_repo=os.getenv("BOT4_GITHUB_FORK_REPO", "").strip(),
        github_fork_token_configured=fork_configured,
        enable_issue_link_sync=parse_env_bool(
            os.getenv("BOT4_ENABLE_ISSUE_LINK_SYNC", ""), default=True
        ),
        issue_link_poll_seconds=int(os.getenv("BOT4_ISSUE_LINK_POLL_SECONDS", "600")),
        issue_link_reconcile_batch_size=int(
            os.getenv("BOT4_ISSUE_LINK_RECONCILE_BATCH_SIZE", "20")
        ),
        issue_link_reconcile_429_backoff_seconds=int(
            os.getenv("BOT4_ISSUE_LINK_RECONCILE_429_BACKOFF_SECONDS", "3600")
        ),
        bot3_state_file=_resolve_bot3_state_file(),
        bot1_state_file=_resolve_bot1_state_file(),
        bot0_state_file=_resolve_bot0_state_file(),
        webhook_max_concurrent=max(
            1, int(os.getenv("BOT4_WEBHOOK_MAX_CONCURRENT", "10"))
        ),
        merge_tombstone_retention_days=max(
            0, int(os.getenv("BOT4_MERGE_TOMBSTONE_RETENTION_DAYS", "90"))
        ),
        merge_tombstone_max_entries=max(
            1, int(os.getenv("BOT4_MERGE_TOMBSTONE_MAX_ENTRIES", "10000"))
        ),
    )
